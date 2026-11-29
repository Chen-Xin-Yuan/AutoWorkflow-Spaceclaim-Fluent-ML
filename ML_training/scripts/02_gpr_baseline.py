# -*- coding: utf-8 -*-
"""
低保真气动系数的高斯过程回归基线
=================================================
数据来源：库里的 `datcom_task ⋈ geometry ⋈ condition`，只取 CL / CD / CM 三项都
      有值的行（即审核通过、系数已回填的低保真算例）。本脚本对库**只 SELECT**，
      用 `mode=ro` 打开，物理上写不进去；取数前核对 `meta.schema_version` 与
      `scripts/db.py` 的 `SCHEMA_VERSION`，不一致就拒绝运行。

模型：CL / CD / CM 各自一个独立的高斯过程回归。三项量级差一个数量级（CL≈3.5、
      CD≈0.6、CM≈-10.9），共用一个多输出 GPR 会共享核超参、互相拖累，所以分开。
      输入做 `StandardScaler`，长度类参数先取 log10（气动量对尺寸接近标度律，
      取对数后核更接近平稳）；输出也标准化，让核超参的量级与目标无关。
      核 = `ConstantKernel × Matern(nu=2.5, ARD) + WhiteKernel`：Matern 比 RBF 更
      贴近工程响应的"局部不光滑"，ARD 给每个输入一个长度尺度，顺带当特征重要性
      的一个粗代理。

超参口径（重要，别把指标当成绩单）：默认 **只在全量数据上优化一次超参**，然后
      10 折交叉验证复用这套超参（`optimizer=None`）。理由是全量 1600 点、17 维
      ARD 时每次边缘似然求值都是 O(n³)，逐折重新优化要几十次 Cholesky，代价与
      收益不成比例。这条口径的代价是 CV 指标略微乐观——它衡量的是"给定超参下
      的预测能力"，不是"含超参选择的泛化误差"。要更严格就用 `--refit-hyper`
      逐折重新优化（慢 10 倍），或者等样本量上去之后再说。

输入：数据库（`--database` > 环境变量 `MISSILE_DB` > `workspace.json` > 默认相对路径）。
输出：`ML_training/artifacts/gpr/<run_id>/`，run_id = `<UTC 时间戳>_<tag>`：
    metrics.json        全部指标、超参、数据指纹、运行配置
    parity_<目标>.png   预测 vs 真值（含 y = x 参考线）
    sigma_<目标>.png    标准化残差 vs 预测标准差（看不确定度是否可信）
    model_<目标>.joblib 全量数据上拟合好的 GPR

用法（必须在装了科学计算栈的解释器里跑，见 ML_training/README.md）：
    conda run -n aero-ml python ML_training/scripts/02_gpr_baseline.py
    conda run -n aero-ml python ML_training/scripts/02_gpr_baseline.py --max-rows 400
    conda run -n aero-ml python ML_training/scripts/02_gpr_baseline.py --refit-hyper --cv-folds 5
    conda run -n aero-ml python ML_training/scripts/02_gpr_baseline.py --database <副本库>

图里的坐标轴用英文：matplotlib 默认字体没有中文字形，写中文会是一排方框。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from joblib import dump
from scipy.optimize import fmin_l_bfgs_b
from sklearn.ensemble import RandomForestRegressor
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.model_selection import KFold, LeaveOneGroupOut
from sklearn.preprocessing import StandardScaler

import matplotlib

matplotlib.use("Agg")  # 无显示环境（脚本、CI）必须用非交互后端
import matplotlib.pyplot as plt  # noqa: E402 —— 必须在 use("Agg") 之后导入

# =============================================================================
# 1. 输入 / 输出 / 参数配置
# =============================================================================
SCRIPT_DIR = Path(__file__).resolve().parent
ML_ROOT = SCRIPT_DIR.parent
WORKSPACE_ROOT = ML_ROOT.parent

OUTPUT_ROOT = ML_ROOT / "artifacts" / "gpr"
RUN_ID_FORMAT = "%Y%m%dT%H%M%SZ"
DEFAULT_TAG = "gpr-baseline"

# 库路径的解析顺序与 scripts/db.py 一致，这里只是照搬优先级，不维护第二份默认值：
# `--database` > 环境变量 MISSILE_DB > workspace.json 的 database > 下面这个相对路径。
DATABASE_ENV = "MISSILE_DB"
DEFAULT_DATABASE_REL = "data_lib/datasets/SQLite/missile.db"

# 目标与数据类型
TARGETS = ("CL", "CD", "CM")
# 11 个主尺寸单独列出来，防止几何字段改名后悄悄漏进特征。
GEOMETRY_LENGTH_KEYS = (
    "L_N", "L", "D",
    "L_W", "C_RW", "C_TW", "B_W",
    "L_F", "C_RF", "C_TF", "B_F",
)
FIN_PARAM_KEYS = ("thickness_percent", "flat_percent", "le_radius",
                  "le_radius_index", "max_thickness_tenths")
CONDITION_KEYS = ("mach", "alpha_deg", "altitude_m")
# 这些列取 log10 再标准化：长度和舵面尺度跨两个数量级，取对数后核才近似平稳。
LOG_COLUMNS = GEOMETRY_LENGTH_KEYS + ("le_radius",)
# 这两个是离散种类，按 one-hot 处理（第一轮只有 hex / cone 各一个水平，列会被常量过滤掉）。
CATEGORICAL_COLUMNS = ("fin_section_type", "nose_shape")

# ---- 交叉验证口径 ----
# row      按行随机分折（旧口径：同一几何的 30 个工况会同时出现在训练与测试，指标偏乐观）；
# geometry 留一几何（每一折留出一只没见过的外形，才是点云/几何模型该报的成绩）。
CV_MODES = ("row", "geometry")
DEFAULT_CV = "geometry"
# ---- 模型 ----
CV_FOLDS = 10
RANDOM_STATE = 0
# 超参优化的 L-BFGS-B 迭代上限。sklearn 默认 15000 次函数求值，对 n≈1600 的 O(n³)
# 边缘似然来说等于不设限；这里收到几十次，实测足够收敛到稳定区间。
HYPERPARAM_MAX_ITER = 80
N_RESTARTS = 1
MATERN_NU = 2.5
WHITE_NOISE_INIT = 0.01
GPR_ALPHA = 1e-10          # 数值抖动，防止 Cholesky 失败；白噪声核另外管噪声

# ---- 基线对照（同一套折，同一批指标；没有对照就无法判断 GPR 到底好在哪）----
RUN_BASELINES = True
RIDGE_ALPHA = 1.0
RF_TREES = 300
# 随机森林固定单进程：joblib 的并行后端在受限环境里要开命名管道，会直接 PermissionError；
# 本数据量（千级样本、十个特征）单进程也就几秒，不值得为它引入进程池。
RF_N_JOBS = 1

# ---- 出图 ----
DPI = 150
PLOT_POINTS_MAX = 4000      # 散点最多画这么多点，多了看不清也慢

SCHEMA_VERSION = None       # 由 _load_db() 填入，与 db.py 保持同一份取值


# =============================================================================
# 2. 路径与库
# =============================================================================
def _workspace_config() -> dict:
    path = WORKSPACE_ROOT / "workspace.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def database_path(cli_value: str | None = None) -> Path:
    """与 scripts/db.py 相同的优先级：命令行 > 环境变量 > workspace.json > 默认值。"""
    if cli_value:
        candidate = Path(cli_value)
        return candidate if candidate.is_absolute() else (WORKSPACE_ROOT / candidate)
    env_value = os.environ.get(DATABASE_ENV)
    if env_value:
        candidate = Path(env_value)
        return candidate if candidate.is_absolute() else (WORKSPACE_ROOT / candidate)
    configured = _workspace_config().get("database")
    relative = configured or DEFAULT_DATABASE_REL
    candidate = Path(relative)
    return candidate if candidate.is_absolute() else (WORKSPACE_ROOT / candidate)


def _load_db():
    """只借 db.py 的 SCHEMA_VERSION，不建立连接、不写库。"""
    scripts_dir = WORKSPACE_ROOT / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import db  # noqa: PLC0415 —— 需要先把 scripts 放进 sys.path
    return db


def fetch_rows(db_path: Path) -> pd.DataFrame:
    """只读取有三项系数且状态已完成的算例。"""
    global SCHEMA_VERSION
    db = _load_db()
    SCHEMA_VERSION = db.SCHEMA_VERSION
    if not db_path.is_file():
        raise SystemExit(f"库不存在：{db_path}\n先用 python scripts\\db.py init 建库并导入数据。")
    columns = ", ".join(GEOMETRY_LENGTH_KEYS)
    sql = f"""
        SELECT t.geometry_id AS geometry_id,
               t.condition_id AS condition_id,
               {columns},
               g.fin_section_type, g.thickness_percent, g.flat_percent, g.le_radius,
               g.le_radius_index, g.max_thickness_tenths, g.nose_shape,
               c.mach, c.alpha_deg, c.altitude_m,
               t.CL AS CL, t.CD AS CD, t.CM AS CM,
               t.run_id AS run_id
        FROM datcom_task AS t
        JOIN geometry  AS g ON g.geometry_id = t.geometry_id
        JOIN condition AS c ON c.condition_id = t.condition_id
        WHERE t.CL IS NOT NULL AND t.CD IS NOT NULL AND t.CM IS NOT NULL
        ORDER BY t.geometry_id, c.mach, c.alpha_deg, c.altitude_m
    """
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        version = connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if version is None or version[0] != db.SCHEMA_VERSION:
            raise SystemExit(
                f"schema_version 不一致：库里是 {version[0] if version else '缺失'}，"
                f"脚本期望 {db.SCHEMA_VERSION}。先跑 python scripts\\db.py init 迁移。")
        frame = pd.read_sql_query(sql, connection)
    finally:
        connection.close()
    return frame


# =============================================================================
# 3. 特征工程
# =============================================================================
def build_features(frame: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """几何 + 工况 → 数值特征矩阵。列名全部保留下来写进 metrics.json。"""
    pieces = [frame[list(GEOMETRY_LENGTH_KEYS)].astype(float)]
    for key in FIN_PARAM_KEYS:
        pieces.append(frame[[key]].astype(float))
    pieces.append(frame[list(CONDITION_KEYS)].astype(float))
    numeric = pd.concat(pieces, axis=1)

    # 10 个主尺寸与舵面尺度取 log10；非正值理论上不会出现（校验挡过），真出现就保留原值
    for key in LOG_COLUMNS:
        if key in numeric.columns:
            column = numeric[key]
            if (column > 0).all():
                numeric[key] = np.log10(column)

    for key in CATEGORICAL_COLUMNS:
        dummies = pd.get_dummies(frame[key].fillna("missing"), prefix=key, dtype=float)
        numeric = pd.concat([numeric, dummies], axis=1)

    # 全 NaN 的列（当前数据里只有 hex，NACA 的两个整数参数就是这种）直接丢掉
    numeric = numeric.dropna(axis=1, how="all")
    # 剩下的缺失值用中位数补：目前不会触发，是为将来混入 naca 留的兜底
    numeric = numeric.fillna(numeric.median(numeric_only=True))
    # 常数列（只有一个水平 one-hot、常量参数）对 GPR 只是浪费一个长度尺度
    constants = [name for name in numeric.columns if numeric[name].nunique(dropna=False) <= 1]
    numeric = numeric.drop(columns=constants)
    if numeric.shape[1] == 0:
        raise SystemExit("特征矩阵是空的：检查库里 geometry / condition 的列是否与配置一致。")
    return numeric, list(numeric.columns)


def log_message(message: str) -> None:
    print(f"[{datetime.now(timezone.utc).strftime(RUN_ID_FORMAT)}] {message}", flush=True)


# =============================================================================
# 4. 模型
# =============================================================================
def make_kernel(dim: int):
    """ConstantKernel × Matern(ARD) + WhiteKernel。

    ARD 给每个输入一个长度尺度；Matern(2.5) 允许响应一阶导数不连续，比 RBF 更
    贴近"局部不光滑"的工程数据。白噪声核让 GPR 自己决定数据里有多少噪声，
    不靠人工设定 alpha。
    """
    return (
        ConstantKernel(1.0, (1e-3, 1e3))
        * Matern(length_scale=np.ones(dim), length_scale_bounds=(1e-2, 1e2), nu=MATERN_NU)
        + WhiteKernel(WHITE_NOISE_INIT, (1e-8, 1e1))
    )


def lbfgs_with_cap(objective, initial_theta, bounds):
    """给 sklearn 的 optimizer 参数用：限制函数求值次数，别让 15000 次默认上限跑飞。"""
    theta_opt, func_min, _ = fmin_l_bfgs_b(
        objective, initial_theta, bounds=bounds, maxiter=HYPERPARAM_MAX_ITER)
    return theta_opt, func_min


def fit_gpr(x: np.ndarray, y: np.ndarray, *, optimize: bool, seed: int,
            n_restarts: int = 0) -> GaussianProcessRegressor:
    model = GaussianProcessRegressor(
        kernel=make_kernel(x.shape[1]),
        alpha=GPR_ALPHA,
        normalize_y=False,          # 目标已由外层 StandardScaler 标准化
        optimizer=lbfgs_with_cap if optimize else None,
        n_restarts_optimizer=n_restarts if optimize else 0,
        random_state=seed,
    )
    model.fit(x, y)
    return model


def clone_with_fixed_hyperparameters(fit_model: GaussianProcessRegressor) -> GaussianProcessRegressor:
    """复用已优化好的核（含超参），交叉验证里只重算后验，不再优化。"""
    return GaussianProcessRegressor(
        kernel=fit_model.kernel_,
        alpha=GPR_ALPHA,
        normalize_y=False,
        optimizer=None,
        n_restarts_optimizer=0,
        random_state=RANDOM_STATE,
    )


def metrics_of(y_true: np.ndarray, y_pred: np.ndarray,
               sigma: np.ndarray | None = None) -> dict:
    result = {
        "r2": float(r2_score(y_true, y_pred)),
        "rmse": float(np.sqrt(mean_squared_error(y_true, y_pred))),
        "mae": float(mean_absolute_error(y_true, y_pred)),
        "n": int(y_true.size),
        "y_mean": float(np.mean(y_true)),
        "y_std": float(np.std(y_true)),
        # RMSE 相对真值标准差：等于"归一化到方差 1"的误差，跨目标可比
        "rmse_over_std": float(np.sqrt(mean_squared_error(y_true, y_pred)) / (np.std(y_true) or 1.0)),
    }
    if sigma is not None:
        z = (y_true - y_pred) / np.maximum(sigma, 1e-12)
        result.update({
            "sigma_mean": float(np.mean(sigma)),
            "z_std": float(np.std(z)),
            "coverage_95": float(np.mean(np.abs(z) <= 1.96)),
        })
    return result


def cross_validate(x: np.ndarray, y: np.ndarray, folds: int, seed: int,
                   *, refit_hyper: bool, groups: np.ndarray | None = None) -> dict:
    """返回 {目标指标, 每折指标, 折外预测}，供后续画图和算覆盖率。

    分折口径由 `groups` 决定：
        不给 `groups`  → `KFold` 按行随机（旧口径；同一几何的 30 个工况会同时出现在
                         训练与测试，指标偏乐观）；
        给了 `groups`  → `LeaveOneGroupOut` 留一几何（`groups` 就是 geometry_id 编码）。
    默认口径：超参在全量上优化一次，各折复用（`optimizer=None`）。`refit_hyper`
    为真时逐折重新优化，慢一个数量级，但指标更严格。
    """
    if groups is None:
        splitter = KFold(n_splits=folds, shuffle=True, random_state=seed)
        splits = list(splitter.split(x))
    else:
        splits = list(LeaveOneGroupOut().split(x, groups=groups))
    oof_pred = np.zeros_like(y)
    oof_sigma = np.zeros_like(y)
    fold_scores = []

    template = None
    if not refit_hyper:
        template = fit_gpr(x, y, optimize=True, seed=seed, n_restarts=N_RESTARTS)

    for index, (train, test) in enumerate(splits):
        model = (fit_gpr(x[train], y[train], optimize=True, seed=seed + index,
                         n_restarts=N_RESTARTS)
                 if refit_hyper else clone_with_fixed_hyperparameters(template))
        model.fit(x[train], y[train])
        mean, std = model.predict(x[test], return_std=True)
        oof_pred[test] = mean
        oof_sigma[test] = std
        fold_scores.append(metrics_of(y[test], mean, std))

    return {
        "overall": metrics_of(y, oof_pred, oof_sigma),
        "folds": fold_scores,
        "oof_pred": oof_pred,
        "oof_sigma": oof_sigma,
        "template": template,
    }


def run_baseline(name: str, factory, x: np.ndarray, y: np.ndarray,
                 folds: int, seed: int, groups: np.ndarray | None = None) -> dict:
    if groups is None:
        split = KFold(n_splits=folds, shuffle=True, random_state=seed).split(x)
    else:
        split = LeaveOneGroupOut().split(x, groups=groups)
    oof = np.zeros_like(y)
    for train, test in split:
        model = factory()
        model.fit(x[train], y[train])
        oof[test] = model.predict(x[test])
    return {"model": name, **metrics_of(y, oof)}


# =============================================================================
# 5. 出图
# =============================================================================
def plot_parity(path: Path, target: str, truth: np.ndarray, pred: np.ndarray,
                model_label: str = "GPR") -> None:
    limit = PLOT_POINTS_MAX
    if truth.size > limit:
        index = np.linspace(0, truth.size - 1, limit).astype(int)
        truth, pred = truth[index], pred[index]
    low = float(min(truth.min(), pred.min()))
    high = float(max(truth.max(), pred.max()))
    span = (high - low) or 1.0
    figure, axis = plt.subplots(figsize=(5.2, 5.0))
    axis.scatter(truth, pred, s=10, alpha=0.55, edgecolors="none")
    axis.plot([low, high], [low, high], "k--", linewidth=1.0, label="y = x")
    axis.set_xlabel(f"{target} (DATCOM)")
    axis.set_ylabel(f"{target} ({model_label}, out-of-fold)")
    axis.set_title(f"{target}: cross-validation (out-of-fold)")
    axis.set_xlim(low - 0.04 * span, high + 0.04 * span)
    axis.set_ylim(low - 0.04 * span, high + 0.04 * span)
    axis.legend(loc="upper left", fontsize=8)
    axis.grid(alpha=0.3)
    figure.tight_layout()
    figure.savefig(path, dpi=DPI)
    plt.close(figure)


def plot_sigma(path: Path, target: str, truth: np.ndarray, pred: np.ndarray,
               sigma: np.ndarray) -> None:
    standardized = (truth - pred) / np.maximum(sigma, 1e-12)
    limit = PLOT_POINTS_MAX
    if standardized.size > limit:
        index = np.linspace(0, standardized.size - 1, limit).astype(int)
        pred, standardized = pred[index], standardized[index]
    figure, axis = plt.subplots(figsize=(5.6, 4.2))
    axis.scatter(pred, standardized, s=10, alpha=0.55, edgecolors="none")
    axis.axhline(0.0, color="k", linewidth=1.0)
    for level in (-1.96, 1.96):
        axis.axhline(level, color="tab:red", linewidth=1.0, linestyle="--")
    axis.set_xlabel(f"{target} predicted mean")
    axis.set_ylabel("standardized residual (y - mu) / sigma")
    axis.set_title(f"{target}: residual vs predictive sigma")
    axis.grid(alpha=0.3)
    figure.tight_layout()
    figure.savefig(path, dpi=DPI)
    plt.close(figure)


# =============================================================================
# 6. 主流程
# =============================================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="低保真气动系数的高斯过程回归基线（只读库，产物落 ML_training/artifacts/gpr/）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "默认口径：超参在全量数据上优化一次，10 折交叉验证复用（快，指标略乐观）。\n"
            "要更严格就用 --refit-hyper 逐折重新优化。"
        ),
    )
    parser.add_argument("--database", default=None,
                        help="库文件路径；默认按 db.py 的优先级解析")
    parser.add_argument("--cv", choices=CV_MODES, default=DEFAULT_CV,
                        help=f"分折口径（默认 {DEFAULT_CV} = 留一几何；row = 按行随机，指标偏乐观）")
    parser.add_argument("--cv-folds", type=int, default=CV_FOLDS,
                        help=f"--cv row 时的折数（默认 {CV_FOLDS}）")
    parser.add_argument("--refit-hyper", action="store_true",
                        help="每折重新优化核超参（慢约 10 倍，指标更严格）")
    parser.add_argument("--max-rows", type=int, default=None,
                        help="只用前 N 行做冒烟测试（默认全量）")
    parser.add_argument("--no-baselines", action="store_true",
                        help="不算 Ridge / RandomForest 对照")
    parser.add_argument("--tag", default=DEFAULT_TAG,
                        help=f"run_id 后缀（默认 {DEFAULT_TAG}）")
    parser.add_argument("--out", default=None,
                        help="输出目录；默认 artifacts/gpr/<run_id>")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    db_path = database_path(args.database)
    log_message(f"读库 {db_path}")
    frame = fetch_rows(db_path)
    if args.max_rows:
        frame = frame.head(args.max_rows)
    if frame.empty:
        raise SystemExit(
            "库里没有可用的低保真系数（datcom_task 的 CL/CD/CM 全空）。\n"
            "先跑 DATCOM 批次并审核入库：python scripts\\dispatch.py --stage datcom --once")

    x_frame, feature_names = build_features(frame)
    log_message(f"{len(frame)} 个算例，{frame['geometry_id'].nunique()} 个几何，"
                f"{frame['condition_id'].nunique()} 个工况，{len(feature_names)} 个特征")

    x_raw = x_frame.to_numpy(dtype=float)
    scaler_x = StandardScaler().fit(x_raw)
    x_scaled = scaler_x.transform(x_raw)
    # 留一几何时按 geometry_id 分组；按行随机时 groups=None
    groups = frame["geometry_id"].to_numpy() if args.cv == "geometry" else None
    fold_text = (f"留一几何（{frame['geometry_id'].nunique()} 折）" if groups is not None
                 else f"{args.cv_folds} 折（按行随机）")
    log_message(f"分折口径：{fold_text}"
                + ("（测试折是训练时没见过的外形）" if groups is not None
                   else "（同一几何会同时出现在训练与测试，指标偏乐观）"))

    run_id = f"{datetime.now(timezone.utc).strftime(RUN_ID_FORMAT)}_{args.tag}"
    out_dir = Path(args.out) if args.out else OUTPUT_ROOT / run_id
    if not out_dir.is_absolute():
        out_dir = WORKSPACE_ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    results: dict = {}
    baselines: dict = {}
    fold_count = args.cv_folds
    for target in TARGETS:
        y_raw = frame[target].to_numpy(dtype=float)
        scaler_y = StandardScaler().fit(y_raw.reshape(-1, 1))
        y_scaled = scaler_y.transform(y_raw.reshape(-1, 1)).ravel()

        log_message(f"[{target}] 交叉验证 {fold_text}"
                    f"（{'逐折优化超参' if args.refit_hyper else '全量超参复用'}）…")
        cv = cross_validate(x_scaled, y_scaled, args.cv_folds, RANDOM_STATE,
                            refit_hyper=args.refit_hyper, groups=groups)

        # 折外预测还在标准化空间里，换回原始单位才能报有物理意义的误差
        pred = scaler_y.inverse_transform(cv["oof_pred"].reshape(-1, 1)).ravel()
        sigma = cv["oof_sigma"] * float(scaler_y.scale_[0])
        overall = metrics_of(y_raw, pred, sigma)
        overall["folds"] = cv["folds"]
        fold_count = len(cv["folds"])

        final_model = cv["template"] or fit_gpr(x_scaled, y_scaled, optimize=True,
                                                seed=RANDOM_STATE, n_restarts=N_RESTARTS)
        kernel_text = str(final_model.kernel_)
        hyperparameters = final_model.kernel_.get_params()

        log_message(f"[{target}] R²={overall['r2']:.4f}  RMSE={overall['rmse']:.4g}"
                    f"  RMSE/std={overall['rmse_over_std']:.3f}"
                    f"  95% 覆盖率={overall['coverage_95']:.3f}")
        log_message(f"[{target}] 核 {kernel_text}")

        plot_parity(out_dir / f"parity_{target}.png", target, y_raw, pred)
        plot_sigma(out_dir / f"sigma_{target}.png", target, y_raw, pred, sigma)
        dump({"model": final_model, "scaler_x": scaler_x, "scaler_y": scaler_y,
              "features": feature_names, "target": target},
             out_dir / f"model_{target}.joblib")

        results[target] = {
            "metrics": overall,
            "kernel": kernel_text,
            "hyperparameters": {key: (str(value) if isinstance(value, np.ndarray) else value)
                                for key, value in hyperparameters.items()},
            "length_scales": (
                {name: float(scale) for name, scale in
                 zip(feature_names, np.atleast_1d(final_model.kernel_.k1.k2.length_scale))}
                if hasattr(final_model.kernel_, "k1") else {}
            ),
        }

        if RUN_BASELINES and not args.no_baselines:
            baselines[target] = [
                run_baseline("ridge", lambda: Ridge(alpha=RIDGE_ALPHA),
                             x_scaled, y_scaled, args.cv_folds, RANDOM_STATE,
                             groups=groups),
                run_baseline("random_forest",
                             lambda: RandomForestRegressor(
                                 n_estimators=RF_TREES, random_state=RANDOM_STATE,
                                 n_jobs=RF_N_JOBS),
                             x_scaled, y_scaled, args.cv_folds, RANDOM_STATE,
                             groups=groups),
            ]
            for entry in baselines[target]:
                # 基线是在标准化空间里评估的，R² 可以直接和 GPR 比，RMSE 不能
                log_message(f"[{target}] 对照 {entry['model']:<14} R²={entry['r2']:.4f}")

    payload = {
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "database": str(db_path),
        "schema_version": SCHEMA_VERSION,
        "rows": int(len(frame)),
        "geometries": int(frame["geometry_id"].nunique()),
        "conditions": int(frame["condition_id"].nunique()),
        "features": feature_names,
        "feature_columns_dropped": "全 NaN / 常数列已在 build_features 里丢掉",
        "cv": {
            "mode": args.cv,
            "folds": fold_count,
            "refit_hyper": bool(args.refit_hyper),
            "seed": RANDOM_STATE,
            "note": ("留一几何：测试折是训练时完全没见过的外形" if groups is not None
                     else "按行随机分折：同一几何会同时出现在训练与测试，指标偏乐观"),
            "hyperparameter_note": ("逐折重新优化核超参" if args.refit_hyper
                                    else "超参一次在全量数据上优化，各折复用"),
        },
        "hyperparam_max_iter": HYPERPARAM_MAX_ITER,
        "targets": results,
        "baselines_standardized_space": baselines,
        "interpreter": sys.executable,
        "numpy": np.__version__,
        "sklearn_version": __import__("sklearn").__version__,
    }
    metrics_path = out_dir / "metrics.json"
    metrics_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                            encoding="utf-8")

    print()
    print(f"{'目标':<6}{'R²':>9}{'RMSE':>12}{'RMSE/std':>10}{'95%覆盖':>10}")
    for target in TARGETS:
        metrics = results[target]["metrics"]
        print(f"{target:<6}{metrics['r2']:>9.4f}{metrics['rmse']:>12.4g}"
              f"{metrics['rmse_over_std']:>10.3f}{metrics['coverage_95']:>10.3f}")
    log_message(f"产物 {out_dir}")
    log_message(f"口径：{len(frame)} 个算例 / {len(feature_names)} 个特征 / "
                f"{frame['geometry_id'].nunique()} 个几何；指标是折外预测在原单位下的 R²/RMSE，"
                "不是训练集拟合优度。")
    log_message("提醒：样本量与特征维数决定了这是基线不是终局；"
                "指标偏低时先加样本，别急着换模型。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
