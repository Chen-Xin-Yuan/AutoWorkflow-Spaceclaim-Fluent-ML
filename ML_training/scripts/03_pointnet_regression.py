# -*- coding: utf-8 -*-
"""
PointNet 端到端回归：点云 → (CL, CD, CM)
=================================================
这条通路直接把**点云**喂进神经网络，不再经过人工描述子或 11 个尺寸。
结构与 PointNet 的分类/分割版本一致，只是把头部换成回归：

    逐点共享 MLP（Conv1d 1×1）：8 → 32 → 64 → 128（每层 BatchNorm + ReLU）
    → 在点数维上取最大值（置换不变、点数无关的形状码 128 维）
    → 拼上标准化后的来流 (mach, alpha_deg)
    → MLP 头：130 → 128 → 64 → 3（CL / CD / CM）

没做的事情（都是刻意的，写在这里免得被当成遗漏）：
  - **没有 T-Net / 输入对齐**：点云本来就是规范坐标系（弹轴 = +X，弹尖在原点，
    十字舵 90°），不存在需要网络自己学的旋转，加 T-Net 只会多出几万参数去拟合噪声。
  - **没有法向、没有颜色**：`04_pointnet_demo.py` 写出的 xyz 不含法向，模型也不需要。
  - **没有逐云归一化**：见 `pc_dataset.py` 头部第 3 条——归一化会把"尺寸不同"这条
    最关键的信息抹掉。
  - **不输出不确定度**：这是确定性网络，metrics.json 里的 coverage 一栏留空；
    要不确定度请看 `04_descriptor_gpr.py`（GPR 自带 sigma）。

交叉验证与 `04_descriptor_gpr.py` 完全同口径：默认 `--cv geometry`（留一几何），
每一折用 27 个几何训练、1 个几何做早停验证、剩下 1 个几何做测试。也就是说测试
时的外形模型**一次都没见过**——这才是点云输入真正要回答的问题。

训练细节：Adam、MSE（在标准化后的目标上）、按折标准化输入与目标、早停耐心
`PATIENCE`、验证损失取三个目标标准化 RMSE 的平均。每个折固定种子，可复现。

输入：点云张量（`pc_dataset.py`）+ 库里的来流与三项系数（只读）。
输出：`ML_training/artifacts/pc_models/<run_id>/`
      metrics.json、parity_<目标>.png、training_history.json、model_fold<k>.pt（可选）

用法：
    conda run -n aero-ml python ML_training/scripts/03_pointnet_regression.py --smoke
    conda run -n aero-ml python ML_training/scripts/03_pointnet_regression.py
    conda run -n aero-ml python ML_training/scripts/03_pointnet_regression.py --cv row
    conda run -n aero-ml python ML_training/scripts/03_pointnet_regression.py -n 1024 --epochs 300

图里的坐标轴用英文：matplotlib 默认字体没有中文字形。
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import torch
from torch import nn

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pc_dataset  # noqa: E402 —— 同目录的点云预处理模块

# =============================================================================
# 1. 输入 / 输出 / 参数配置
# =============================================================================
ML_ROOT = SCRIPT_DIR.parent
WORKSPACE_ROOT = ML_ROOT.parent
OUTPUT_ROOT = ML_ROOT / "artifacts" / "pc_models"
RUN_ID_FORMAT = "%Y%m%dT%H%M%SZ"
DEFAULT_TAG = "pointnet"

TARGETS = ("CL", "CD", "CM")
CONDITION_FEATURES = ("mach", "alpha_deg")

# ---- 点云 ----
# 训练默认 512 点：PointNet 的逐点 MLP 计算量与点数线性相关，2048 点在 CPU 上逐折
# 训练会慢到不可用；512 点在高斯/最远点采样下已经覆盖弹身与舵面（见 pc_dataset 的
# `--check` 报告）。要更密的点就加 `-n 1024`，时间大致翻倍。
DEFAULT_N_POINTS = 512
DEFAULT_SAMPLER = "fps"

# ---- 网络 ----
POINT_WIDTHS = (32, 64, 128)   # 逐点 MLP 三层宽度
HEAD_HIDDEN = (128, 64)        # 池化后回归头
DROPOUT = 0.10
USE_BATCH_NORM = True

# ---- 训练 ----
# 固定轮数 + 余弦退火，不靠验证集早停：留一几何时验证集只有 1 个外形（30 行），
# 用它早停噪声太大（实测最好轮次在第 19～20 轮就"以为"收敛了）。要恢复早停就用
# `--val-geometries 1`，那时每个折会从训练集里再留出一个几何当验证。
DEFAULT_EPOCHS = 80
PATIENCE = 40                  # 只在给了验证集时生效
DEFAULT_VAL_GEOMETRIES = 0     # 0 = 不用验证集（固定轮数训练完取最后一轮）
BATCH_SIZE = 32
LEARNING_RATE = 1e-3
WEIGHT_DECAY = 1e-4
GRAD_CLIP = 1.0
TORCH_THREADS = min(8, torch.get_num_threads())

# ---- 交叉验证 ----
CV_MODES = ("geometry", "row")
DEFAULT_CV = "geometry"
DEFAULT_FOLDS = 10
RANDOM_STATE = 0

# ---- 出图 ----
DPI = 150

_BASELINE = None


def baseline():
    """复用 `02_gpr_baseline.py` 的指标与画图（同一口径）。"""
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
# 2. 模型
# =============================================================================
class PointNetRegressor(nn.Module):
    """逐点 MLP + 最大池化 + 来流条件 → 三个气动系数。"""

    def __init__(self, in_channels: int, condition_dim: int, n_targets: int,
                 widths=POINT_WIDTHS, head_hidden=HEAD_HIDDEN, dropout=DROPOUT):
        super().__init__()
        layers = []
        previous = in_channels
        for width in widths:
            layers.append(nn.Conv1d(previous, width, 1))
            if USE_BATCH_NORM:
                layers.append(nn.BatchNorm1d(width))
            layers.append(nn.ReLU(inplace=True))
            previous = width
        self.point_encoder = nn.Sequential(*layers)

        head = []
        previous = previous + condition_dim
        for width in head_hidden:
            head.extend([nn.Linear(previous, width), nn.ReLU(inplace=True),
                         nn.Dropout(dropout)])
            previous = width
        head.append(nn.Linear(previous, n_targets))
        self.head = nn.Sequential(*head)

    def forward(self, points: torch.Tensor, conditions: torch.Tensor) -> torch.Tensor:
        """`points` 形状 (B, C, P)；`conditions` 形状 (B, k)。"""
        features = self.point_encoder(points)          # (B, w, P)
        pooled = torch.max(features, dim=2).values     # (B, w) —— 置换不变
        return self.head(torch.cat([pooled, conditions], dim=1))


# =============================================================================
# 3. 数据整理
# =============================================================================
def prepare_tensors(dataset: pc_dataset.PointCloudDataset):
    """把数据集整理成 (X 点云张量, C 条件, Y 目标, 组标识)。

    X 形状 (行数, 通道, 点数)：每一行是该工况所用几何的那份点云（同几何共用一份，
    这里按行展开成连续内存，844 × 8 × 512 × 4 B ≈ 14 MB，一次建好反复用）。
    """
    rows = dataset.frame
    lookup = {key: index for index, key in enumerate(dataset.geometry_ids)}
    per_row = np.stack([dataset.clouds[key] for key in rows["geometry_id"]])
    points = torch.from_numpy(per_row).permute(0, 2, 1).contiguous().float()
    conditions = torch.from_numpy(
        rows[list(CONDITION_FEATURES)].to_numpy(dtype=np.float32))
    targets = torch.from_numpy(rows[list(TARGETS)].to_numpy(dtype=np.float32))
    groups = rows["geometry_id"].map(lookup).to_numpy(dtype=np.int64)
    return points, conditions, targets, groups


def write_oof_csv(path, frame, truth, prediction, covered) -> None:
    """把折外预测落成 CSV：留着它才能复查指标、重画图、和别的模型逐行对比。"""
    import csv

    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\r\n")
        writer.writerow(["geometry_id", "condition_id", "mach", "alpha_deg"]
                        + [f"{name}_true" for name in TARGETS]
                        + [f"{name}_pred" for name in TARGETS])
        for row_index, row in enumerate(frame.itertuples(index=False)):
            if not covered[row_index]:
                continue
            writer.writerow(
                [row.geometry_id, row.condition_id, row.mach, row.alpha_deg]
                + [f"{truth[row_index, c]:.8g}" for c in range(len(TARGETS))]
                + [f"{prediction[row_index, c]:.8g}" for c in range(len(TARGETS))])


def iter_splits(mode: str, groups: np.ndarray, n_rows: int, folds: int, seed: int):
    """按几何分组（留一几何）或按行随机分折。"""
    from sklearn.model_selection import KFold, LeaveOneGroupOut

    rows = np.zeros(n_rows)
    if mode == "geometry":
        yield from LeaveOneGroupOut().split(rows, groups=groups)
        return
    splitter = KFold(n_splits=folds, shuffle=True, random_state=seed)
    yield from splitter.split(rows)


def _standardize(values: torch.Tensor, index) -> tuple:
    """按训练折的均值/标准差标准化，返回 (标准化后的全部, 均值, 标准差)。"""
    reference = values[index]
    mean = reference.mean(dim=0, keepdim=True)
    std = reference.std(dim=0, keepdim=True).clamp_min(1e-8)
    return (values - mean) / std, mean, std


# =============================================================================
# 4. 训练一个折
# =============================================================================
def train_fold(points, conditions, targets, train_idx, val_idx, test_idx,
               *, seed: int, epochs: int, batch: int, patience: int | None,
               verbose: bool = False) -> dict:
    """训练一个折并返回测试集预测（原始单位）与训练历史。

    `patience` 为 None 时不用验证集：固定轮数 + 余弦退火，取最后一轮的权重。
    给了验证集则按验证损失早停并回滚到最好的一轮。
    """
    torch.manual_seed(seed)
    generator = torch.Generator().manual_seed(seed)

    normalized_conditions, _, _ = _standardize(conditions, train_idx)
    normalized_targets, target_mean, target_std = _standardize(targets, train_idx)

    model = PointNetRegressor(
        in_channels=int(points.shape[1]),
        condition_dim=int(conditions.shape[1]),
        n_targets=int(targets.shape[1]))
    optimizer = torch.optim.Adam(model.parameters(), lr=LEARNING_RATE,
                                 weight_decay=WEIGHT_DECAY)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(epochs, 1))
    loss_function = nn.MSELoss()

    best_state = copy.deepcopy(model.state_dict())
    best_loss = float("inf")
    best_epoch = 0
    history = []
    stale = 0
    started = time.monotonic()
    use_validation = patience is not None and val_idx is not None and val_idx.numel() > 0

    for epoch in range(1, epochs + 1):
        model.train()
        order = torch.randperm(train_idx.numel(), generator=generator)
        shuffled = train_idx[order]
        total = 0.0
        for start in range(0, shuffled.numel(), batch):
            index = shuffled[start:start + batch]
            optimizer.zero_grad(set_to_none=True)
            prediction = model(points[index], normalized_conditions[index])
            loss = loss_function(prediction, normalized_targets[index])
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), GRAD_CLIP)
            optimizer.step()
            total += float(loss.item()) * index.numel()
        scheduler.step()
        train_loss = total / max(shuffled.numel(), 1)

        if use_validation:
            model.eval()
            with torch.no_grad():
                val_prediction = model(points[val_idx], normalized_conditions[val_idx])
                val_loss = float(loss_function(val_prediction,
                                               normalized_targets[val_idx]).item())
            history.append({"epoch": epoch, "train_mse": train_loss, "val_mse": val_loss})
            if val_loss < best_loss - 1e-6:
                best_loss, best_epoch, stale = val_loss, epoch, 0
                best_state = copy.deepcopy(model.state_dict())
            else:
                stale += 1
                if stale >= patience:
                    break
        else:
            history.append({"epoch": epoch, "train_mse": train_loss})
            best_state = copy.deepcopy(model.state_dict())
            best_epoch = epoch
            best_loss = train_loss
        if verbose and epoch % 20 == 0:
            detail = (f"  val {history[-1]['val_mse']:.4f}" if use_validation else "")
            log_message(f"    epoch {epoch:3d}  train {train_loss:.4f}{detail}")

    model.load_state_dict(best_state)
    model.eval()
    with torch.no_grad():
        test_prediction = model(points[test_idx], normalized_conditions[test_idx])
        test_prediction = test_prediction * target_std + target_mean
        val_prediction = model(points[val_idx], normalized_conditions[val_idx]) \
            if use_validation else None
        if val_prediction is not None:
            val_prediction = val_prediction * target_std + target_mean
    return {
        "prediction": test_prediction.numpy().astype(np.float64),
        "val_prediction": None if val_prediction is None
        else val_prediction.numpy().astype(np.float64),
        "stopped_epoch": history[-1]["epoch"] if history else 0,
        "best_epoch": best_epoch,
        "best_val_mse": best_loss if use_validation else None,
        "seconds": time.monotonic() - started,
        "history": history,
    }


# =============================================================================
# 5. 主流程
# =============================================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PointNet 端到端回归：点云 → CL/CD/CM")
    parser.add_argument("--database", help="库文件路径（默认按 db.py 的优先级解析）")
    parser.add_argument("-n", "--n-points", type=int, default=DEFAULT_N_POINTS,
                        help=f"每几何点数（默认 {DEFAULT_N_POINTS}）")
    parser.add_argument("--sampler", choices=pc_dataset.SAMPLERS, default=DEFAULT_SAMPLER,
                        help=f"点云采样方式（默认 {DEFAULT_SAMPLER}）")
    parser.add_argument("--sampling-seed", type=int, default=pc_dataset.DEFAULT_SEED,
                        help="点云采样种子")
    parser.add_argument("--cv", choices=CV_MODES, default=DEFAULT_CV,
                        help=f"交叉验证口径（默认 {DEFAULT_CV} = 留一几何）")
    parser.add_argument("--folds", type=int, default=DEFAULT_FOLDS,
                        help=f"--cv row 时的折数（默认 {DEFAULT_FOLDS}）")
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS,
                        help=f"每个折最多训练多少轮（默认 {DEFAULT_EPOCHS}）")
    parser.add_argument("--patience", type=int, default=PATIENCE,
                        help=f"早停耐心，只在 --val-geometries > 0 时生效（默认 {PATIENCE}）")
    parser.add_argument("--val-geometries", type=int, default=DEFAULT_VAL_GEOMETRIES,
                        help=f"每折从训练集里再留几个几何做验证/早停"
                             f"（默认 {DEFAULT_VAL_GEOMETRIES} = 不设验证集，固定轮数训练）")
    parser.add_argument("--batch-size", type=int, default=BATCH_SIZE,
                        help=f"批大小（默认 {BATCH_SIZE}）")
    parser.add_argument("--smoke", action="store_true",
                        help="只跑 2 折做冒烟测试，不写产物")
    parser.add_argument("--verbose", action="store_true", help="每 20 轮打印一次损失")
    parser.add_argument("--tag", default=DEFAULT_TAG, help=f"run_id 后缀（默认 {DEFAULT_TAG}）")
    parser.add_argument("--out", help=f"输出目录；默认 {OUTPUT_ROOT}\\<run_id>")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.n_points <= 0 or args.epochs <= 0:
        raise SystemExit("--n-points / --epochs 必须是正整数。")
    torch.set_num_threads(TORCH_THREADS)

    db_path = pc_dataset.database_path(args.database)
    dataset = pc_dataset.build_dataset(
        db_path, n_points=args.n_points, sampler=args.sampler,
        seed=args.sampling_seed, use_labels=True)
    points, conditions, targets, groups = prepare_tensors(dataset)
    frame = dataset.frame
    log_message(f"数据：{len(frame)} 行 / {len(dataset.geometry_ids)} 个几何 / "
                f"点云 {tuple(points.shape)}（行 × 通道 × 点数）/ "
                f"条件 2 维 / 目标 {len(TARGETS)} 个")

    model = PointNetRegressor(in_channels=int(points.shape[1]),
                              condition_dim=int(conditions.shape[1]),
                              n_targets=int(targets.shape[1]))
    parameters = sum(item.numel() for item in model.parameters())
    log_message(f"模型：PointNet {list(POINT_WIDTHS)} + 头 {list(HEAD_HIDDEN)}，"
                f"参数量 {parameters:,}；torch {torch.__version__}，"
                f"线程 {TORCH_THREADS}")

    splits = list(iter_splits(args.cv, groups, len(frame), args.folds, RANDOM_STATE))
    if args.smoke:
        splits = splits[:2]
    log_message(f"交叉验证：{'留一几何' if args.cv == 'geometry' else f'随机 {args.folds} 折'}"
                f"，共 {len(splits)} 折" + ("（--smoke 只跑前 2 折）" if args.smoke else ""))

    oof_prediction = np.zeros((len(frame), len(TARGETS)))
    covered = np.zeros(len(frame), dtype=bool)
    fold_log = []
    started = time.monotonic()

    for fold, (train_index, test_index) in enumerate(splits):
        # 验证集：默认不设（固定轮数）；给了 --val-geometries 就从训练折里再留几个几何
        patience = None
        if args.val_geometries > 0 and args.cv == "geometry":
            unique = np.unique(groups[train_index])
            count = min(args.val_geometries, max(1, unique.size - 1))
            chosen = [unique[(fold + offset) % unique.size] for offset in range(count)]
            val_mask = np.isin(groups[train_index], chosen)
            if not val_mask.any():
                val_mask[: max(1, train_index.size // 10)] = True
            val_index = train_index[val_mask]
            fit_index = train_index[~val_mask]
            patience = args.patience
        elif args.val_geometries > 0:
            rng = np.random.default_rng(RANDOM_STATE + fold)
            order = rng.permutation(train_index.size)
            cut = max(1, int(0.15 * train_index.size))
            val_index = train_index[order[:cut]]
            fit_index = train_index[order[cut:]]
            patience = args.patience
        else:
            val_index = np.array([], dtype=np.int64)
            fit_index = train_index

        train_index_t = torch.from_numpy(fit_index)
        val_index_t = torch.from_numpy(val_index)
        test_index_t = torch.from_numpy(test_index)
        result = train_fold(points, conditions, targets, train_index_t, val_index_t,
                            test_index_t, seed=RANDOM_STATE + fold,
                            epochs=args.epochs, batch=args.batch_size,
                            patience=patience, verbose=args.verbose)
        oof_prediction[test_index] = result["prediction"]
        covered[test_index] = True
        entry = {
            "fold": fold,
            "n_train": int(fit_index.size),
            "n_val": int(val_index.size),
            "n_test": int(test_index.size),
            "best_epoch": result["best_epoch"],
            "stopped_epoch": result["stopped_epoch"],
            "best_val_mse": result["best_val_mse"],
            "seconds": round(result["seconds"], 1),
        }
        if args.cv == "geometry":
            entry["held_out"] = sorted(frame.loc[test_index, "geometry_id"].unique().tolist())
        fold_log.append({**entry, "history": result["history"]})
        log_message(f"  fold {fold + 1}/{len(splits)}：训练 {entry['n_train']} / "
                    f"验证 {entry['n_val']} / 测试 {entry['n_test']} 行，"
                    f"最好第 {entry['best_epoch']} 轮，{entry['seconds']:.1f}s"
                    + (f"，留出 {entry['held_out'][0]}" if args.cv == "geometry" else ""))

    module = baseline()
    truth = targets.numpy().astype(np.float64)
    metrics = {}
    for column, target in enumerate(TARGETS):
        metrics[target] = module.metrics_of(
            truth[covered, column], oof_prediction[covered, column])
    elapsed = time.monotonic() - started
    log_message(f"训练完成，总用时 {elapsed / 60:.1f} 分钟")

    for column, target in enumerate(TARGETS):
        log_message(f"[{target}] R²={metrics[target]['r2']:.4f}  "
                    f"RMSE={metrics[target]['rmse']:.4g}  "
                    f"RMSE/std={metrics[target]['rmse_over_std']:.3f}")

    print()
    print(f"{'目标':<6}{'R²':>9}{'RMSE':>12}{'RMSE/std':>10}")
    for target in TARGETS:
        print(f"{target:<6}{metrics[target]['r2']:>9.4f}{metrics[target]['rmse']:>12.4g}"
              f"{metrics[target]['rmse_over_std']:>10.3f}")

    if args.smoke:
        log_message("--smoke：只跑 2 折，不写产物。")
        return 0

    run_id = f"{datetime.now(timezone.utc).strftime(RUN_ID_FORMAT)}_{args.tag}"
    out_dir = Path(args.out) if args.out else OUTPUT_ROOT / run_id
    if not out_dir.is_absolute():
        out_dir = WORKSPACE_ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    for column, target in enumerate(TARGETS):
        module.plot_parity(out_dir / f"parity_{target}.png", target,
                           truth[covered, column], oof_prediction[covered, column],
                           model_label="PointNet")
    write_oof_csv(out_dir / "oof_predictions.csv", frame, truth, oof_prediction, covered)

    payload = {
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": "pointnet",
        "database": str(db_path),
        "rows": int(len(frame)),
        "geometries": int(len(dataset.geometry_ids)),
        "cv": {"mode": args.cv, "folds": len(splits), "seed": RANDOM_STATE,
               "note": ("留一几何：测试折是训练时完全没见过的外形"
                        if args.cv == "geometry" else "按行随机分折（同一几何会同时出现在训练与测试）")},
        "point_cloud": dataset.summary(),
        "network": {"point_widths": list(POINT_WIDTHS), "head_hidden": list(HEAD_HIDDEN),
                    "dropout": DROPOUT, "batch_norm": USE_BATCH_NORM,
                    "parameters": parameters, "torch": torch.__version__,
                    "uncertainty": "无（确定性网络，不做 MC dropout）"},
        "training": {"epochs": args.epochs, "val_geometries": args.val_geometries,
                     "patience": args.patience if args.val_geometries else None,
                     "batch_size": args.batch_size, "learning_rate": LEARNING_RATE,
                     "weight_decay": WEIGHT_DECAY, "grad_clip": GRAD_CLIP},
        "targets": metrics,
        "folds": fold_log,
        "seconds": round(elapsed, 1),
    }
    (out_dir / "metrics.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8")
    log_message(f"产物 {out_dir}")
    log_message(f"口径：{len(frame)} 个算例 / {len(dataset.geometry_ids)} 个几何 / "
                f"点云 {args.n_points} 点 × {points.shape[1]} 通道；"
                f"交叉验证 = {args.cv}；指标是折外预测在原单位下的 R²/RMSE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
