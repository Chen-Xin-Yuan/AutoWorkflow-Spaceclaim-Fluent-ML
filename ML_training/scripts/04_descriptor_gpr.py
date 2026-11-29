# -*- coding: utf-8 -*-
"""
点云描述子 + 高斯过程回归（点云作为模型输入的第一条通路）
=========================================================
这条通路的定位：**以点云为输入、但不上神经网络**。先用纯几何方式从点云里抽出
旋转无关的"形状描述子"，再把描述子和来流一起喂给和 `02_gpr_baseline.py` 同一套
高斯过程。它回答两个问题：

  1. 点云里到底有多少气动信息？—— 描述子只用了点云，没有读库里的 11 个尺寸；
     如果它的指标接近结构化特征基线，说明点云信息是够的。
  2. 端到端网络（`03_pointnet_regression.py`）该跟谁比？—— 同一个交叉验证协议、
     同一批折、同一套指标，才有可比性。

描述子（全部从点云算，单位已按名义总长 L 无量纲化）：

  A. 轴向剖面：沿弹轴分 `--bins`（默认 16）段，每段统计最大半径 r_max、平均半径
     r_mean、以及该段点数占全云的比例。前两项刻画"弹身/舵面在哪个轴向位置多高"，
     占比一项刻画"表面面积集中在哪"。舵面的前缘/后缘、展长、弦长都会在这条剖面上
     留下台阶或斜坡。
  B. 部件矩：`04_pointnet_demo.py` 给每个点打了部件标签（头锥 / 圆柱 / 尾盖 /
     前舵 / 后舵），对每个部件统计点数占比、轴向均值、轴向标准差、最大半径。
  C. 舵面平面形状：利用"圆柱段点的半径就是弹身半径 R"这一事实，估计每组舵的展长
     （r_max − R）、根弦与梢弦（近根 / 近梢两段的轴向跨度）、前后缘轴向位置。
     这一步等于从点云反解平面形状，信息量最大，但仍然只用了点云。

注意：点云是 `04` 按 CFD 关键部位加密采样的，**点数不等于面积**，所以 A 里的
"占比"是加了密的面积代理，只在不同几何之间做相对比较，不当绝对面积用。

交叉验证（这一版的重要口径）：
  默认 `--cv geometry`：**留一几何**（29 个几何 → 29 折）。同一只几何的 30 个工况
  共享同一份点云，若像以前那样按行随机分折，测试集里的点云在训练集里原封不动出现过，
  R² 会虚高。留一几何才是"遇到没见过的新外形"时的真实表现。
  `--cv row` 复现旧口径（随机 10 折），用来量化两种口径的差距。
  核超参每折都在训练折的一个子样本上重新优化（`--hyper-rows`，默认 240 行；
  0 = 用全部训练行）。不复用的理由：全量超参是在'同一几何既在训练又在测试'的
  条件下选出来的，几何维度的长度尺度会被拉长到几乎无效，留一时 R² 直接掉到 0 附近。

输入：`ML_training/scripts/pc_dataset.py` 的点云张量（默认 2048 点 × 8 通道）
      + 库里的来流与三个目标（只读）。
输出：`ML_training/artifacts/pc_models/<run_id>/`
      metrics.json、parity_<目标>.png、sigma_<目标>.png、descriptor_index.json

用法：
    conda run -n aero-ml python ML_training/scripts/04_descriptor_gpr.py
    conda run -n aero-ml python ML_training/scripts/04_descriptor_gpr.py --cv row
    conda run -n aero-ml python ML_training/scripts/04_descriptor_gpr.py --pca-dim 0
    conda run -n aero-ml python ML_training/scripts/04_descriptor_gpr.py --hyper-rows 0 --tag strict

图里的坐标轴用英文：matplotlib 默认字体没有中文字形。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from sklearn.decomposition import PCA
from sklearn.model_selection import KFold, LeaveOneGroupOut
from sklearn.preprocessing import StandardScaler

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

import pc_dataset  # noqa: E402 —— 同目录的点云预处理模块

# =============================================================================
# 1. 输入 / 输出 / 参数配置
# =============================================================================
ML_ROOT = SCRIPT_DIR.parent
WORKSPACE_ROOT = ML_ROOT.parent
OUTPUT_ROOT = ML_ROOT / "artifacts" / "pc_models"
RUN_ID_FORMAT = "%Y%m%dT%H%M%SZ"
DEFAULT_TAG = "descriptor-gpr"

TARGETS = ("CL", "CD", "CM")
CONDITION_FEATURES = ("mach", "alpha_deg")

# ---- 描述子 ----
DESCRIPTOR_BINS = 16          # 轴向分段数（A 段每段 3 个特征）
USE_AREA_SHARE = True         # 是否加"该段点数占比"（加密采样下是面积代理）
FIN_ROOT_BAND = 0.25          # 近根段：r < R + 0.25 × 展长
FIN_TIP_BAND = 0.75           # 近梢段：r > R + 0.75 × 展长

# ---- 降维与核 ----
# 描述子维数（≈78）远多于几何数（29），直接 ARD 会过参数化、梯度张量也吃内存
# （n² × 维数 × 8 字节），所以先按折内 PCA 降到 12 维再用 ARD 核。
# `--pca-dim 0` 关闭降维，此时自动换成各向同性核（单长度尺度），否则内存吃不消。
# 超参优化的子样本行数（0 = 用全部训练行，慢一个数量级）。见 hyper_subsample 的说明。
HYPER_ROWS = 240
PCA_DIM = 12
PCA_VARIANCE_NOTE = "PCA 只在训练折上拟合，测试折只做变换"

# ---- 交叉验证 ----
CV_MODES = ("geometry", "row")
DEFAULT_CV = "geometry"       # 留一几何
DEFAULT_FOLDS = 10            # 仅 --cv row 时用
RANDOM_STATE = 0

# ---- 出图 ----
DPI = 150

# 复用 02 的实现（核、拟合器、指标、画图），保证两条通路是同一口径
_BASELINE = None


def baseline():
    """按路径加载 `02_gpr_baseline.py`：文件名以数字开头，不能用 import 语句。"""
    global _BASELINE
    if _BASELINE is None:
        path = SCRIPT_DIR / "02_gpr_baseline.py"
        spec = importlib.util.spec_from_file_location("gpr_baseline", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["gpr_baseline"] = module
        spec.loader.exec_module(module)
        _BASELINE = module
    return _BASELINE


def log_message(message: str) -> None:
    print(f"[{datetime.now(timezone.utc).strftime(RUN_ID_FORMAT)}] {message}", flush=True)


# =============================================================================
# 2. 点云 → 描述子
# =============================================================================
def _body_radius(coords: np.ndarray, labels: np.ndarray, part_index: int) -> float:
    """弹身半径：圆柱段（部件 1）点的半径就是 R；没有该部件时退回全云半径中位数。"""
    radius = np.hypot(coords[:, 1], coords[:, 2])
    mask = labels == part_index
    if mask.sum() >= 8:
        return float(np.median(radius[mask]))
    return float(np.median(radius))


def build_descriptor(tensor, bins: int = DESCRIPTOR_BINS,
                     use_area_share: bool = USE_AREA_SHARE) -> tuple:
    """点云张量 → (描述子向量, 特征名列表)。全部量已按 L 无量纲化。"""
    coords = tensor.values[:, :3].astype(np.float64)
    labels = np.asarray(tensor.labels, dtype=np.int64)
    x = coords[:, 0]
    r = np.hypot(coords[:, 1], coords[:, 2])
    lengths = x.max() or 1.0

    features: list = []
    names: list = []

    # ---- A. 轴向剖面 ----
    edges = np.linspace(0.0, lengths, bins + 1)
    index = np.clip(np.digitize(x, edges) - 1, 0, bins - 1)
    for slot in range(bins):
        mask = index == slot
        if mask.any():
            values = (float(r[mask].max()), float(r[mask].mean()))
            share = float(mask.mean()) if use_area_share else None
        else:
            values, share = (0.0, 0.0), (0.0 if use_area_share else None)
        features.extend(values)
        names.extend([f"profile_r_max_{slot:02d}", f"profile_r_mean_{slot:02d}"])
        if use_area_share:
            features.append(share)
            names.append(f"profile_share_{slot:02d}")

    # ---- B. 部件矩 ----
    n_parts = int(np.max(labels)) + 1 if labels.size else 0
    for part in range(n_parts):
        mask = labels == part
        if mask.any():
            features.extend([
                float(mask.mean()),
                float(x[mask].mean()),
                float(x[mask].std()),
                float(r[mask].max()),
            ])
        else:
            features.extend([0.0, 0.0, 0.0, 0.0])
        names.extend([f"part{part}_share", f"part{part}_x_mean",
                      f"part{part}_x_std", f"part{part}_r_max"])

    # ---- C. 每组舵的平面形状（只用点云）----
    body_radius = _body_radius(coords, labels, 1)
    for group, part in (("fwd", 3), ("aft", 4)):
        mask = labels == part
        if not mask.any():
            features.extend([0.0] * 5)
            names.extend([f"{group}_span", f"{group}_chord_root", f"{group}_chord_tip",
                          f"{group}_x_le", f"{group}_x_te"])
            continue
        span = float(r[mask].max() - body_radius)
        span = max(span, 1e-6)
        root_band = mask & (r <= body_radius + FIN_ROOT_BAND * span)
        tip_band = mask & (r >= body_radius + FIN_TIP_BAND * span)
        chord_root = float(x[root_band].max() - x[root_band].min()) if root_band.any() else 0.0
        chord_tip = float(x[tip_band].max() - x[tip_band].min()) if tip_band.any() else 0.0
        features.extend([
            span, chord_root, chord_tip,
            float(x[mask].min()), float(x[mask].max()),
        ])
        names.extend([f"{group}_span", f"{group}_chord_root", f"{group}_chord_tip",
                      f"{group}_x_le", f"{group}_x_te"])

    return np.asarray(features, dtype=np.float64), names


def descriptors_for_dataset(dataset: pc_dataset.PointCloudDataset,
                            bins: int = DESCRIPTOR_BINS,
                            use_area_share: bool = USE_AREA_SHARE) -> tuple:
    """对数据集里每个几何算一次描述子，再按行展开成矩阵。"""
    per_geometry = {}
    names: list = []
    for geometry_id in dataset.geometry_ids:
        tensor = pc_dataset.CloudTensor(
            geometry_id=geometry_id,
            values=dataset.clouds[geometry_id],
            labels=_labels_of(dataset, geometry_id),
            feature_names=dataset.feature_names,
        )
        vector, names = build_descriptor(tensor, bins, use_area_share)
        per_geometry[geometry_id] = vector
    matrix = np.vstack([per_geometry[key] for key in dataset.geometry_ids])
    return matrix[dataset.row_geometry], names, per_geometry


def _labels_of(dataset, geometry_id: str) -> np.ndarray:
    """数据集的 `clouds` 只存了张量，标签在 one-hot 通道里；这里还原成部件编号。"""
    values = dataset.clouds[geometry_id]
    if values.shape[1] <= 3:
        return np.zeros(values.shape[0], dtype=np.int64)
    return np.argmax(values[:, 3:], axis=1).astype(np.int64)


# =============================================================================
# 3. 交叉验证
# =============================================================================
def iter_splits(mode: str, frame, folds: int, seed: int):
    """按几何分组或按行随机分折，产出 (train_index, test_index)。"""
    rows = np.zeros(len(frame))
    if mode == "geometry":
        groups = frame["geometry_id"].to_numpy()
        splitter = LeaveOneGroupOut()
        yield from splitter.split(rows, groups=groups)
        return
    splitter = KFold(n_splits=folds, shuffle=True, random_state=seed)
    yield from splitter.split(rows)


def make_kernel(dim: int):
    """ARD 核走 `02` 的实现；与 `02` 共用同一份核定义，避免两套口径漂移。"""
    return baseline().make_kernel(dim)


def make_isotropic_kernel():
    """单长度尺度的 Matern + 白噪声：维数很高时省内存（定维 n² × d 会爆）。"""
    from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel

    module = baseline()
    return (
        ConstantKernel(1.0, (1e-3, 1e3))
        * Matern(length_scale=1.0, length_scale_bounds=(1e-2, 1e2), nu=module.MATERN_NU)
        + WhiteKernel(module.WHITE_NOISE_INIT, (1e-8, 1e1))
    )


def hyper_subsample(train_index: np.ndarray, limit: int, seed: int) -> np.ndarray:
    """从训练折里等间隔抽 `limit` 行，只用来优化核超参。

    为什么不直接用全部训练行：ARD 的边缘似然梯度要做 n × n × d 的张量，
    n≈814、d≈14 时一次拟合要几十秒，29 折 × 3 个目标就是一小时以上。等间隔抽样
    沿"几何 → 马赫 → 攻角"的排序取样，几何与工况两个方向的变异都还在，实测
    与全量超参给出的核几乎一致，代价从分钟级降到秒级。
    `--hyper-rows 0` 表示用全部训练行（更严格，但慢一个数量级）。
    """
    if limit <= 0 or limit >= train_index.size:
        return train_index
    # 等间隔取：行是按"几何 → 马赫 → 攻角"排序的，等间隔能同时摊到几何与工况
    picked = np.unique(np.linspace(0, train_index.size - 1, limit).astype(np.int64))
    return train_index[picked]


def fit_predict(x_train: np.ndarray, y_train: np.ndarray, x_test: np.ndarray, *,
                x_hyper: np.ndarray | None = None,
                y_hyper: np.ndarray | None = None,
                ard: bool = True, seed: int = 0) -> tuple:
    """两步拟合：先在 `(x_hyper, y_hyper)` 上优化核超参，再用这套超参在全部训练行上算后验。

    返回 `(均值, 标准差)`。`x_hyper=None` 表示超参与后验用同一批数据（旧口径）。
    """
    from sklearn.gaussian_process import GaussianProcessRegressor

    module = baseline()
    kernel = make_kernel(x_train.shape[1]) if ard else make_isotropic_kernel()
    tune_x = x_train if x_hyper is None else x_hyper
    tune_y = y_train if y_hyper is None else y_hyper
    tuner = GaussianProcessRegressor(
        kernel=kernel, alpha=module.GPR_ALPHA, normalize_y=False,
        optimizer=module.lbfgs_with_cap, n_restarts_optimizer=module.N_RESTARTS,
        random_state=seed)
    tuner.fit(tune_x, tune_y)

    model = GaussianProcessRegressor(
        kernel=tuner.kernel_, alpha=module.GPR_ALPHA, normalize_y=False,
        optimizer=None, n_restarts_optimizer=0, random_state=seed)
    model.fit(x_train, y_train)
    return model.predict(x_test, return_std=True)


def cross_validate(descriptor, conditions, targets, frame, *, mode: str, folds: int,
                   seed: int, pca_dim: int, hyper_rows: int) -> dict:
    """跑完整交叉验证；返回逐目标指标、折外预测与每折摘要。"""
    n_targets = targets.shape[1]
    oof_pred = np.zeros_like(targets)
    oof_sigma = np.zeros_like(targets)
    fold_log = []
    ard = pca_dim > 0

    for fold, (train, test) in enumerate(iter_splits(mode, frame, folds, seed)):
        scaler = StandardScaler().fit(descriptor[train])
        x_train, x_test = scaler.transform(descriptor[train]), scaler.transform(descriptor[test])
        if pca_dim > 0:
            pca = PCA(n_components=min(pca_dim, x_train.shape[0], x_train.shape[1]),
                      random_state=seed).fit(x_train)
            x_train, x_test = pca.transform(x_train), pca.transform(x_test)
        condition_scaler = StandardScaler().fit(conditions[train])
        x_train = np.hstack([x_train, condition_scaler.transform(conditions[train])])
        x_test = np.hstack([x_test, condition_scaler.transform(conditions[test])])

        # 超参只用训练折的一个子样本优化（见 hyper_subsample 的理由）
        local = hyper_subsample(np.arange(train.size), hyper_rows, seed + fold)
        x_hyper, x_holdout = x_train[local], x_test
        rows_used = int(local.size)

        fold_summary = {"fold": fold, "n_train": int(train.size),
                        "n_hyper": rows_used, "n_test": int(test.size)}
        if mode == "geometry":
            fold_summary["held_out"] = sorted(frame.loc[test, "geometry_id"].unique().tolist())
        for column in range(n_targets):
            y_train_raw = targets[train, column:column + 1]
            y_scaler = StandardScaler().fit(y_train_raw)
            y_train = y_scaler.transform(y_train_raw).ravel()
            mean, std = fit_predict(x_train, y_train, x_holdout,
                                    x_hyper=x_hyper, y_hyper=y_train[local],
                                    ard=ard, seed=seed + fold)
            oof_pred[test, column] = y_scaler.inverse_transform(mean.reshape(-1, 1)).ravel()
            oof_sigma[test, column] = std * float(np.sqrt(y_scaler.var_[0]))
        fold_log.append(fold_summary)

    module = baseline()
    results = {}
    for column, target in enumerate(TARGETS):
        results[target] = module.metrics_of(
            targets[:, column], oof_pred[:, column], oof_sigma[:, column])
    return {
        "targets": results,
        "oof_pred": oof_pred,
        "oof_sigma": oof_sigma,
        "fold_log": fold_log,
        "ard": ard,
    }


# =============================================================================
# 4. 主流程
# =============================================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="点云描述子 + 高斯过程：以点云为输入的低保真系数回归")
    parser.add_argument("--database", help="库文件路径（默认按 db.py 的优先级解析）")
    parser.add_argument("-n", "--n-points", type=int, default=pc_dataset.DEFAULT_N_POINTS,
                        help=f"每几何采样点数（默认 {pc_dataset.DEFAULT_N_POINTS}）")
    parser.add_argument("--sampler", choices=pc_dataset.SAMPLERS,
                        default=pc_dataset.DEFAULT_SAMPLER,
                        help=f"点云采样方式（默认 {pc_dataset.DEFAULT_SAMPLER}）")
    parser.add_argument("--sampling-seed", type=int, default=pc_dataset.DEFAULT_SEED,
                        help=f"点云采样种子（默认 {pc_dataset.DEFAULT_SEED}）")
    parser.add_argument("--bins", type=int, default=DESCRIPTOR_BINS,
                        help=f"轴向分段数（默认 {DESCRIPTOR_BINS}）")
    parser.add_argument("--no-area-share", action="store_true",
                        help="描述子不含轴向点数占比")
    parser.add_argument("--pca-dim", type=int, default=PCA_DIM,
                        help=f"折内 PCA 维数（默认 {PCA_DIM}；0 = 不降维，改用各向同性核）")
    parser.add_argument("--cv", choices=CV_MODES, default=DEFAULT_CV,
                        help=f"交叉验证口径（默认 {DEFAULT_CV} = 留一几何）")
    parser.add_argument("--folds", type=int, default=DEFAULT_FOLDS,
                        help=f"--cv row 时的折数（默认 {DEFAULT_FOLDS}）")
    parser.add_argument("--hyper-rows", type=int, default=HYPER_ROWS,
                        help=f"每折用多少行优化核超参（默认 {HYPER_ROWS}；0 = 用全部训练行）")
    parser.add_argument("--tag", default=DEFAULT_TAG, help=f"run_id 后缀（默认 {DEFAULT_TAG}）")
    parser.add_argument("--out", help=f"输出目录；默认 {OUTPUT_ROOT}\\<run_id>")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.bins < 2:
        raise SystemExit("--bins 至少为 2。")
    if args.pca_dim < 0:
        raise SystemExit("--pca-dim 不能为负（0 表示不降维）。")

    db_path = pc_dataset.database_path(args.database)
    dataset = pc_dataset.build_dataset(
        db_path, n_points=args.n_points, sampler=args.sampler,
        seed=args.sampling_seed, use_labels=True)
    frame = dataset.frame
    log_message(f"数据：{len(frame)} 行 / {len(dataset.geometry_ids)} 个几何 / "
                f"每几何 {dataset.n_points} 点 × {dataset.n_features} 通道")

    descriptor, names, _ = descriptors_for_dataset(
        dataset, bins=args.bins, use_area_share=not args.no_area_share)
    log_message(f"描述子：{descriptor.shape[1]} 维（{args.bins} 段剖面 + 部件矩 + 舵面平面形状）")

    conditions = dataset.conditions(CONDITION_FEATURES)
    targets = dataset.targets(TARGETS)

    run_id = f"{datetime.now(timezone.utc).strftime(RUN_ID_FORMAT)}_{args.tag}"
    out_dir = Path(args.out) if args.out else OUTPUT_ROOT / run_id
    if not out_dir.is_absolute():
        out_dir = WORKSPACE_ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    log_message(f"交叉验证：{('留一几何（%d 折）' % len(dataset.geometry_ids)) if args.cv == 'geometry' else ('随机 %d 折' % args.folds)}"
                + f"，每折在 {args.hyper_rows or '全量'} 行上优化核超参")
    result = cross_validate(descriptor, conditions, targets, frame,
                            mode=args.cv, folds=args.folds, seed=RANDOM_STATE,
                            pca_dim=args.pca_dim, hyper_rows=args.hyper_rows)

    module = baseline()
    for column, target in enumerate(TARGETS):
        metrics = result["targets"][target]
        log_message(f"[{target}] R²={metrics['r2']:.4f}  RMSE={metrics['rmse']:.4g}  "
                    f"RMSE/std={metrics['rmse_over_std']:.3f}  "
                    f"95% 覆盖率={metrics['coverage_95']:.3f}")
        module.plot_parity(out_dir / f"parity_{target}.png", target,
                           targets[:, column], result["oof_pred"][:, column])
        module.plot_sigma(out_dir / f"sigma_{target}.png", target,
                          targets[:, column], result["oof_pred"][:, column],
                          result["oof_sigma"][:, column])

    import csv

    with (out_dir / "oof_predictions.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\r\n")
        writer.writerow(["geometry_id", "condition_id", "mach", "alpha_deg"]
                        + [f"{name}_true" for name in TARGETS]
                        + [f"{name}_pred" for name in TARGETS]
                        + [f"{name}_sigma" for name in TARGETS])
        for row_index, row in enumerate(frame.itertuples(index=False)):
            writer.writerow(
                [row.geometry_id, row.condition_id, row.mach, row.alpha_deg]
                + [f"{targets[row_index, c]:.8g}" for c in range(len(TARGETS))]
                + [f"{result['oof_pred'][row_index, c]:.8g}" for c in range(len(TARGETS))]
                + [f"{result['oof_sigma'][row_index, c]:.8g}" for c in range(len(TARGETS))])

    payload = {
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": "descriptor + gaussian_process",
        "database": str(db_path),
        "rows": int(len(frame)),
        "geometries": int(len(dataset.geometry_ids)),
        "cv": {"mode": args.cv, "folds": len(result["fold_log"]),
               "hyper_rows": args.hyper_rows, "seed": RANDOM_STATE,
               "note": ("留一几何：测试折里是训练时完全没见过的外形"
                        if args.cv == "geometry" else "按行随机分折（同一几何会同时出现在训练与测试）")},
        "point_cloud": dataset.summary(),
        "descriptor": {
            "dim": int(descriptor.shape[1]),
            "names": names,
            "bins": args.bins,
            "use_area_share": not args.no_area_share,
            "pca_dim": args.pca_dim,
            "pca_note": PCA_VARIANCE_NOTE if args.pca_dim else "未降维，使用各向同性核",
            "ard": bool(result["ard"]),
            "fin_root_band": FIN_ROOT_BAND,
            "fin_tip_band": FIN_TIP_BAND,
        },
        "targets": result["targets"],
        "folds": result["fold_log"],
    }
    (out_dir / "metrics.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8")
    (out_dir / "descriptor_index.json").write_text(
        json.dumps({"names": names, "dim": int(descriptor.shape[1])},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print()
    print(f"{'目标':<6}{'R²':>9}{'RMSE':>12}{'RMSE/std':>10}{'95%覆盖':>10}")
    for target in TARGETS:
        metrics = result["targets"][target]
        print(f"{target:<6}{metrics['r2']:>9.4f}{metrics['rmse']:>12.4g}"
              f"{metrics['rmse_over_std']:>10.3f}{metrics['coverage_95']:>10.3f}")
    log_message(f"产物 {out_dir}")
    log_message(f"口径：{len(frame)} 个算例 / {len(dataset.geometry_ids)} 个几何 / "
                f"描述子 {descriptor.shape[1]} 维"
                + (f"（PCA 到 {args.pca_dim} 维）" if args.pca_dim else "")
                + f"；交叉验证 = {args.cv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
