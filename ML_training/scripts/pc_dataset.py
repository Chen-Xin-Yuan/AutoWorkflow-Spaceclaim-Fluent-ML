# -*- coding: utf-8 -*-
"""
点云数据预处理：把 `04_pointnet_demo.py` 写出的点云变成模型输入张量
=================================================================
为什么要有这一层：`datcom_task` 里存的是"几何 + 来流 → CL/CD/CM"，几何本身只有
16 个标量；要让模型以**点云**为输入，就必须先把每个几何的点云读进来、采样成固定
点数、把坐标与部件标签整理成通道，再按工况把"同一份点云 + 不同来流"拼成样本。
这一段是纯预处理，不训练任何模型，可以被 `03_pointnet_regression.py`（神经网络）
与 `04_descriptor_gpr.py`（描述子 + 高斯过程）共用。

预处理口径（每条都有理由，改之前先读）：

  1. 点数：默认 2048 点/几何（`--n-points`）。原始点云是 16384 点，`04` 已在
     舵面、前缘/后缘、根梢、锥顶、肩部、舵身交界、底缘做过 CFD 加密，所以这里只
     做**降采样**，不做均匀重采样以外的任何"修补"。
  2. 采样方式：默认 `fps`（最远点采样，结果对采样点分布的覆盖更均匀，且对 16384→2048
     这种 8:1 的压缩比随机采样更稳）；`random` 用于对照。两者都固定种子，**同一个
     几何永远采到同一批点**（种子由 `几何标识 + 全局种子` 派生，与遍历顺序无关）。
  3. 归一化：**只做全局缩放，不做逐云归一化**。坐标除以名义总长 `L`（3.69 m）变成
     无量纲量。逐云归一化（重心平移到原点、按自身包围盒缩放到单位球）会把"这个
     几何比那个几何长/展长更大"这一信息抹掉——而 CL/CD/CM 恰恰要看尺寸，所以不这么做。
     弹尖本来就在 x=0、y/z 关于 x 轴对称，也不需要平移。
  4. 通道：`[x/L, y/L, z/L] + 部件标签 one-hot`（默认 5 类：头锥/圆柱/尾盖/前舵/后舵，
     标签数量从 meta 的 `part_labels` 读，不在这里写死）。部件标签是 `04` 免费给出的，
     让模型能区分"舵面上的点"与"弹身上的点"，是这一点云相比纯坐标最重要的额外信息。
  5. 来流条件**不**塞进点云通道，而是在模型里作为全局特征与池化后的形状特征拼接
     （`PointNet` 的标准做法：形状用共享点 MLP + 最大池化提取，来流在头部拼进来）。
     这样同一份点云张量可以被 30 个工况共用，显存/内存只要一份。
  6. 只取 CL / CD / CM 三项都有值的行（与 `02_gpr_baseline.py` 同一口径）；缺失的
     几何（DATCOM 多马赫崩溃、没有任务行）在报告里点名列出，不静默跳过。

缓存：采样结果按 `(几何标识, 点数, 采样方式, 种子, 是否带标签, 源文件大小+修改时间)`
      哈希后落到 `ML_training/artifacts/pc_cache/<hash>.npz`。点云文件被重新生成
      （mtime 变化）时缓存自动失效；`--no-cache` 强制重算。

输入：`data_lib/datasets/point_clouds/<geometry_id>/<tag>_pointcloud.xyz`
      与同名 `_labels.txt`、`_meta.json`（三份都由 `04_pointnet_demo.py` 写出）；
      数据库 `datcom_task ⋈ condition`（只取工况与三项系数，**只读**打开）。
输出：
      `--check`            终端表格 + 退出码（0 全部可用 / 1 有问题）
      `--out <npz>`        打包好的点云张量：每个几何一个数组，键就是 geometry_id
      `--report <json>`    预处理统计（点数、通道、采样方式、每几何的部件占比、问题清单）

用法：
    conda run -n aero-ml python ML_training/scripts/pc_dataset.py --check
    conda run -n aero-ml python ML_training/scripts/pc_dataset.py --check --all-clouds
    conda run -n aero-ml python ML_training/scripts/pc_dataset.py --out ML_training/artifacts/pc_cache/all_2048.npz --report ML_training/artifacts/pc_cache/report.json
    conda run -n aero-ml python ML_training/scripts/pc_dataset.py --check -n 1024 --sampler random
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

# =============================================================================
# 1. 输入 / 输出 / 参数配置
# =============================================================================
# 路径全部相对本脚本推导：ML_training/scripts/ → ML_training/ → 仓库根。
SCRIPT_DIR = Path(__file__).resolve().parent
ML_ROOT = SCRIPT_DIR.parent
WORKSPACE_ROOT = ML_ROOT.parent

# 点云根目录：与 `04_pointnet_demo.py` 的默认输出根一致（一个几何一个子目录）。
POINT_CLOUD_ROOT = WORKSPACE_ROOT / "data_lib" / "datasets" / "point_clouds"
# 采样缓存目录（.gitignore 已排除 ML_training/artifacts/）。
CACHE_ROOT = ML_ROOT / "artifacts" / "pc_cache"
CLOUD_NAME_GLOB = "*_pointcloud.xyz"
LABEL_NAME_GLOB = "*_pointcloud_labels.txt"
META_NAME_GLOB = "*_meta.json"

# ---- 采样 ----
DEFAULT_N_POINTS = 2048
SAMPLERS = ("fps", "random")
DEFAULT_SAMPLER = "fps"
DEFAULT_SEED = 0
# 缓存文件名的哈希长度（够用且不产生超长文件名）
CACHE_KEY_LEN = 16

# ---- 通道 ----
# 三个坐标按名义总长归一化；标签 one-hot 的维数在运行时从 meta 读，不在这里写死。
LENGTH_SCALE_M = 3.69
USE_PART_LABELS = True

# 出图分辨率（--figure）
DPI = 150

# ---- 数据库：优先级与 `scripts/db.py` 一致，不维护第二份默认值 ----
DATABASE_ENV = "MISSILE_DB"
DEFAULT_DATABASE_REL = "data_lib/datasets/SQLite/missile.db"
TARGETS = ("CL", "CD", "CM")
CONDITION_KEYS = ("mach", "alpha_deg", "altitude_m")


# =============================================================================
# 2. 库与路径
# =============================================================================
def _workspace_config() -> dict:
    path = WORKSPACE_ROOT / "workspace.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def database_path(cli_value=None) -> Path:
    """与 `scripts/db.py` 相同的优先级：命令行 > 环境变量 > workspace.json > 默认值。"""
    if cli_value:
        candidate = Path(cli_value)
    elif os.environ.get(DATABASE_ENV):
        candidate = Path(os.environ[DATABASE_ENV])
    else:
        candidate = Path(_workspace_config().get("database") or DEFAULT_DATABASE_REL)
    if not candidate.is_absolute():
        candidate = WORKSPACE_ROOT / candidate
    return candidate.resolve()


def _load_db():
    """只借 `db.py` 的 SCHEMA_VERSION 与几何字段顺序，不写库。"""
    scripts_dir = WORKSPACE_ROOT / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import db  # noqa: PLC0415 —— 需要先把 scripts 放进 sys.path
    return db


def log_message(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    print(f"[{stamp}] {message}", flush=True)


# =============================================================================
# 3. 读库：一行一个工况（几何标识 + 来流 + 三个目标）
# =============================================================================
def fetch_flow_rows(db_path: Path) -> pd.DataFrame:
    """取有 CL/CD/CM 的工况行；只 SELECT，`mode=ro` 打开。

    返回列：geometry_id / condition_id / mach / alpha_deg / altitude_m / CL / CD / CM。
    几何的 16 个参数不在这里取——点云张量已经表达了几何，标量参数只在对照基线里用。
    """
    db = _load_db()
    if not db_path.is_file():
        raise SystemExit(f"库不存在：{db_path}\n先跑 python scripts\\db.py init 并导入数据。")
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        version = connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if version is None or version[0] != db.SCHEMA_VERSION:
            raise SystemExit(
                f"schema_version 不一致：库里是 {version[0] if version else '缺失'}，"
                f"脚本期望 {db.SCHEMA_VERSION}。先跑 python scripts\\db.py init 迁移。")
        frame = pd.read_sql_query(
            """
            SELECT t.geometry_id AS geometry_id,
                   t.condition_id AS condition_id,
                   c.mach AS mach, c.alpha_deg AS alpha_deg, c.altitude_m AS altitude_m,
                   t.CL AS CL, t.CD AS CD, t.CM AS CM
            FROM datcom_task AS t
            JOIN condition AS c ON c.condition_id = t.condition_id
            WHERE t.CL IS NOT NULL AND t.CD IS NOT NULL AND t.CM IS NOT NULL
            ORDER BY t.geometry_id, c.mach, c.alpha_deg, c.altitude_m
            """, connection)
    finally:
        connection.close()
    if frame.empty:
        raise SystemExit("库里没有任何带系数的算例：先跑 DATCOM 并入库。")
    return frame


def list_cloud_geometries() -> list:
    """点云目录下现有的几何标识（目录名就是标识），按标识排序保证可复现。"""
    if not POINT_CLOUD_ROOT.is_dir():
        return []
    return sorted(path.name for path in POINT_CLOUD_ROOT.iterdir() if path.is_dir())


# =============================================================================
# 4. 读一份点云（xyz + labels + meta）
# =============================================================================
def _first_match(directory: Path, pattern: str) -> Path | None:
    matches = sorted(directory.glob(pattern))
    return matches[0] if matches else None


def read_cloud(geometry_id: str, root: Path | None = None) -> tuple:
    """返回 `(points (N,3) float32, labels (N,) int64, meta dict)`。

    xyz 是纯文本 `x y z`（8 位小数）、labels 是每行一个整数（部件编号），
    两者行数必须一致——不一致说明文件被手工改过或写了一半，直接报错。
    """
    directory = Path(root or POINT_CLOUD_ROOT) / geometry_id
    if not directory.is_dir():
        raise FileNotFoundError(f"没有点云目录：{directory}")
    xyz_path = _first_match(directory, CLOUD_NAME_GLOB)
    label_path = _first_match(directory, LABEL_NAME_GLOB)
    meta_path = _first_match(directory, META_NAME_GLOB)
    if xyz_path is None or label_path is None:
        raise FileNotFoundError(
            f"{directory} 缺少 {CLOUD_NAME_GLOB} 或 {LABEL_NAME_GLOB}；"
            "重新生成：python DATCOM\\scripts\\04_pointnet_demo.py --geometry-id "
            f"{geometry_id}")
    points = np.loadtxt(xyz_path, dtype=np.float32)
    if points.ndim != 2 or points.shape[1] != 3:
        raise ValueError(f"{xyz_path.name} 不是 N×3 的点表，形状 {points.shape}")
    labels = np.loadtxt(label_path, dtype=np.int64)
    if labels.shape != (points.shape[0],):
        raise ValueError(
            f"{geometry_id}：点 {points.shape[0]} 个，标签 {labels.size} 个，数量不一致")
    meta = {}
    if meta_path is not None:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    return points, labels, meta


def part_label_count(meta: dict, labels: np.ndarray | None = None) -> int:
    """部件类别数：优先取 meta 的 `part_labels`（`04` 写进去的），没有就按标签最大值推断。"""
    part_labels = meta.get("part_labels") or {}
    if part_labels:
        return len(part_labels)
    if labels is not None and labels.size:
        return int(labels.max()) + 1
    return 0


# =============================================================================
# 5. 采样
# =============================================================================
def _geometry_seed(geometry_id: str, seed: int) -> int:
    """每个几何一个自己的种子：同种子同点集，且与遍历顺序、并行度无关。"""
    digest = hashlib.sha1(f"{geometry_id}|{seed}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


def farthest_point_sampling(points: np.ndarray, count: int, seed: int) -> np.ndarray:
    """最远点采样：逐个挑"离已选点集最远"的点，结果对点云覆盖均匀。

    O(count × N)。16384 → 2048 约 0.3 s/几何，只在第一次运行时算，之后走缓存。
    第一个点按种子随机取，否则所有几何都从同一个下标开始，容易系统性偏向某处。
    """
    total = len(points)
    if count >= total:
        return np.arange(total)
    rng = np.random.default_rng(seed)
    chosen = np.empty(count, dtype=np.int64)
    chosen[0] = int(rng.integers(total))
    # 到已选点集的最近距离平方；第一轮只有第一个点
    distances = np.sum((points - points[chosen[0]]) ** 2, axis=1, dtype=np.float64)
    for index in range(1, count):
        selected = int(np.argmax(distances))
        chosen[index] = selected
        distances = np.minimum(
            distances,
            np.sum((points - points[selected]) ** 2, axis=1, dtype=np.float64))
    return chosen


def sample_indices(points: np.ndarray, count: int, sampler: str, seed: int) -> np.ndarray:
    if sampler == "fps":
        return farthest_point_sampling(points, count, seed)
    if sampler == "random":
        total = len(points)
        if count >= total:
            return np.arange(total)
        rng = np.random.default_rng(seed)
        return np.sort(rng.choice(total, size=count, replace=False))
    raise ValueError(f"未知采样方式：{sampler!r}（可选 {', '.join(SAMPLERS)}）")


# =============================================================================
# 6. 点云 → 张量（坐标 + 部件标签 one-hot）
# =============================================================================
@dataclass
class CloudTensor:
    """一个几何的点云张量。

    `values` 形状 (n_points, 3 + n_labels)：前 3 列是 x/L、y/L、z/L，其后是部件标签
    one-hot。`labels` 是采样点的原始部件编号（画图 / 统计用）。`meta` 是源点云的
    meta（含 11 个主尺寸，用来核对"这份点云确实是库里那只几何"）。
    """

    geometry_id: str
    values: np.ndarray
    labels: np.ndarray
    feature_names: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    source: str = ""
    from_cache: bool = False


def cloud_feature_names(n_labels: int, use_labels: bool = USE_PART_LABELS) -> list:
    names = ["x_over_L", "y_over_L", "z_over_L"]
    if use_labels and n_labels:
        names += [f"part_{index}" for index in range(n_labels)]
    return names


def cloud_to_tensor(geometry_id: str, n_points: int = DEFAULT_N_POINTS,
                    sampler: str = DEFAULT_SAMPLER, seed: int = DEFAULT_SEED,
                    use_labels: bool = USE_PART_LABELS,
                    root: Path | None = None) -> CloudTensor:
    """读点云 → 采样 → 拼通道。不做逐云归一化（理由见文件头第 3 条）。"""
    points, labels, meta = read_cloud(geometry_id, root)
    n_labels = part_label_count(meta, labels)
    indices = sample_indices(points, n_points, sampler,
                             _geometry_seed(geometry_id, seed))
    sampled = points[indices]
    sampled_labels = labels[indices]

    channels = [sampled.astype(np.float32) / np.float32(LENGTH_SCALE_M)]
    if use_labels and n_labels:
        onehot = np.zeros((len(indices), n_labels), dtype=np.float32)
        # 越界标签会在这里暴露（点云生成端与标签文件对不上）
        if sampled_labels.max(initial=-1) >= n_labels or sampled_labels.min(initial=0) < 0:
            raise ValueError(
                f"{geometry_id}：标签取值范围 {sampled_labels.min()}–{sampled_labels.max()}，"
                f"超出 meta 声明的 {n_labels} 类")
        onehot[np.arange(len(indices)), sampled_labels] = 1.0
        channels.append(onehot)
    values = np.concatenate(channels, axis=1).astype(np.float32)

    return CloudTensor(
        geometry_id=geometry_id,
        values=values,
        labels=sampled_labels,
        feature_names=cloud_feature_names(n_labels, use_labels),
        meta=meta,
        source=str(Path(root or POINT_CLOUD_ROOT) / geometry_id),
    )


# =============================================================================
# 7. 缓存
# =============================================================================
def _cache_key(geometry_id: str, n_points: int, sampler: str, seed: int,
               use_labels: bool) -> str:
    """缓存键：包含源 xyz 的大小与修改时间，点云重新生成后自动失效。"""
    directory = POINT_CLOUD_ROOT / geometry_id
    xyz_path = _first_match(directory, CLOUD_NAME_GLOB) if directory.is_dir() else None
    stamp = ""
    if xyz_path is not None:
        stat = xyz_path.stat()
        stamp = f"{stat.st_size}:{stat.st_mtime_ns}"
    raw = f"{geometry_id}|{n_points}|{sampler}|{seed}|{int(use_labels)}|{stamp}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:CACHE_KEY_LEN]


def load_cloud_tensor(geometry_id: str, *, n_points: int = DEFAULT_N_POINTS,
                      sampler: str = DEFAULT_SAMPLER, seed: int = DEFAULT_SEED,
                      use_labels: bool = USE_PART_LABELS, cache: bool = True,
                      root: Path | None = None) -> CloudTensor:
    """带缓存的 `cloud_to_tensor`：命中缓存时不再读 16384 点的原始文件。"""
    if not cache or root is not None:
        return cloud_to_tensor(geometry_id, n_points, sampler, seed, use_labels, root)

    key = _cache_key(geometry_id, n_points, sampler, seed, use_labels)
    cache_path = CACHE_ROOT / f"{key}.npz"
    if cache_path.is_file():
        with np.load(cache_path, allow_pickle=False) as bundle:
            values = bundle["values"]
            labels = bundle["labels"]
            meta = json.loads(str(bundle["meta"]))
        return CloudTensor(
            geometry_id=geometry_id,
            values=values,
            labels=labels,
            feature_names=list(meta.get("feature_names") or []),
            meta=meta.get("cloud_meta") or {},
            source=meta.get("source", ""),
            from_cache=True,
        )

    tensor = cloud_to_tensor(geometry_id, n_points, sampler, seed, use_labels, root)
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        cache_path,
        values=tensor.values,
        labels=tensor.labels,
        meta=np.array(json.dumps({
            "feature_names": tensor.feature_names,
            "source": tensor.source,
            "n_points": n_points,
            "sampler": sampler,
            "seed": seed,
            "use_labels": use_labels,
            # 只留核对需要的字段，源 meta 整份进 npz 会让缓存文件变大
            "cloud_meta": {
                "main_dimensions": tensor.meta.get("main_dimensions"),
                "nose_shape": (tensor.meta.get("geometry") or {}).get("nose_shape"),
                "part_labels": tensor.meta.get("part_labels"),
                "checks": tensor.meta.get("checks"),
            },
        }, ensure_ascii=False)),
    )
    return tensor


# =============================================================================
# 8. 数据集
# =============================================================================
@dataclass
class PointCloudDataset:
    """训练用的点云数据集视图。

    - `clouds[geometry_id]` → (n_points, n_features) 张量（同一几何的 30 个工况共用）
    - `frame` → 一行一个工况，含 mach / alpha_deg / CL / CD / CM
    - `row_geometry[row]` → 该行在 `geometry_ids` 里的下标
    """

    clouds: dict
    feature_names: list
    frame: pd.DataFrame
    row_geometry: np.ndarray
    geometry_ids: list
    meta: dict

    @property
    def n_points(self) -> int:
        return next(iter(self.clouds.values())).shape[0]

    @property
    def n_features(self) -> int:
        return next(iter(self.clouds.values())).shape[1]

    def conditions(self, keys=("mach", "alpha_deg")) -> np.ndarray:
        return self.frame[list(keys)].to_numpy(dtype=np.float64)

    def targets(self, keys=TARGETS) -> np.ndarray:
        return self.frame[list(keys)].to_numpy(dtype=np.float64)

    def summary(self) -> dict:
        return {
            "geometries": len(self.geometry_ids),
            "rows": int(len(self.frame)),
            "conditions": int(self.frame["condition_id"].nunique()),
            "n_points": int(self.n_points),
            "n_features": int(self.n_features),
            "feature_names": list(self.feature_names),
            "sampler": self.meta.get("sampler"),
            "seed": self.meta.get("seed"),
            "length_scale_m": LENGTH_SCALE_M,
            "normalization": "坐标除以名义总长 L；不做逐云归一化（保留尺寸信息）",
        }


def build_dataset(db_path: Path, *, n_points: int = DEFAULT_N_POINTS,
                  sampler: str = DEFAULT_SAMPLER, seed: int = DEFAULT_SEED,
                  use_labels: bool = USE_PART_LABELS, cache: bool = True,
                  frame: pd.DataFrame | None = None) -> PointCloudDataset:
    """把"库里的系数行"与"点云张量"对齐成一个数据集。

    缺哪只几何的点云就直接报错并列出全部缺失项——静默跳过会让训练集悄悄变小，
    指标变得不可比。
    """
    frame = fetch_flow_rows(db_path) if frame is None else frame
    geometry_ids = sorted(frame["geometry_id"].unique())
    available = set(list_cloud_geometries())
    missing = [key for key in geometry_ids if key not in available]
    if missing:
        raise SystemExit(
            f"{len(missing)} 个几何没有点云：" + ", ".join(missing)
            + "\n先生成：python DATCOM\\scripts\\05_batch_pointcloud.py "
              "-g " + " ".join(missing[:3]) + (" ..." if len(missing) > 3 else ""))

    clouds = {}
    feature_names = []
    for geometry_id in geometry_ids:
        tensor = load_cloud_tensor(geometry_id, n_points=n_points, sampler=sampler,
                                   seed=seed, use_labels=use_labels, cache=cache)
        clouds[geometry_id] = tensor.values
        feature_names = tensor.feature_names

    lookup = {key: index for index, key in enumerate(geometry_ids)}
    row_geometry = frame["geometry_id"].map(lookup).to_numpy(dtype=np.int64)
    return PointCloudDataset(
        clouds=clouds,
        feature_names=feature_names,
        frame=frame.reset_index(drop=True),
        row_geometry=row_geometry,
        geometry_ids=geometry_ids,
        meta={"sampler": sampler, "seed": seed, "n_points": n_points,
              "use_labels": use_labels, "cache": cache},
    )


# =============================================================================
# 9. 自检与报告
# =============================================================================
GENERATED_HINT = (
    "重新生成点云：python DATCOM\\scripts\\05_batch_pointcloud.py -g <geometry_id>")


def check_geometry(geometry_id: str, *, row: dict | None, n_points: int,
                   sampler: str, seed: int, use_labels: bool) -> tuple:
    """核对一个几何的点云能不能当输入用。返回 `(ok, 问题列表, 统计 dict)`。"""
    problems = []
    stats: dict = {"geometry_id": geometry_id}
    try:
        tensor = load_cloud_tensor(geometry_id, n_points=n_points, sampler=sampler,
                                   seed=seed, use_labels=use_labels)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        return False, [str(exc)], stats

    values = tensor.values
    coords = values[:, :3] * LENGTH_SCALE_M
    stats.update({
        "n_points": int(values.shape[0]),
        "n_features": int(values.shape[1]),
        "from_cache": bool(tensor.from_cache),
        "bbox_min": np.round(coords.min(axis=0), 4).tolist(),
        "bbox_max": np.round(coords.max(axis=0), 4).tolist(),
        "r_max": round(float(np.hypot(coords[:, 1], coords[:, 2]).max()), 4),
    })
    part_counts = np.bincount(tensor.labels, minlength=values.shape[1] - 3 or 1)
    total = int(part_counts.sum()) or 1
    stats["part_share"] = {
        str(index): round(float(count) / total, 3)
        for index, count in enumerate(part_counts) if count}

    # ① 通道数与坐标范围：坐标应是"除以 L 后的无量纲量"，落在这个区间之外说明归一化错了
    if values.shape[0] != n_points:
        problems.append(f"采样点数是 {values.shape[0]}，期望 {n_points}")
    if not np.isfinite(values).all():
        problems.append("张量里有 NaN / inf")
    if float(np.abs(values[:, :3]).max()) > 2.0:
        problems.append("坐标超出 ±2 L，检查归一化")

    # ② 与库里该几何的 11 个主尺寸逐项比对：点云和库必须描述同一只几何
    if row:
        cloud_dimensions = tensor.meta.get("main_dimensions") or {}
        for key, value in row.items():
            produced = cloud_dimensions.get(key)
            if produced is None or abs(float(produced) - float(value)) > 1e-9:
                problems.append(f"{key}: 点云 {produced} ≠ 库 {value}")
        checks = (tensor.meta.get("checks") or {})
        failed = [name for name, ok in checks.items() if not ok]
        if failed:
            problems.append("点云自检未通过：" + ", ".join(failed))

    # ③ 部件标签必须覆盖多个部件：全是同一类说明标签文件对错了云
    nonzero_parts = int((part_counts > 0).sum())
    stats["parts_present"] = nonzero_parts
    if values.shape[1] > 3 and nonzero_parts < 3:
        problems.append(f"只覆盖 {nonzero_parts} 个部件，标签可能错位")
    return (not problems), problems, stats


def run_check(args) -> int:
    db_path = database_path(args.database)
    db = _load_db()
    frame = fetch_flow_rows(db_path)
    with_coefficients = sorted(frame["geometry_id"].unique())
    available = set(list_cloud_geometries())

    if args.all_clouds:
        targets = sorted(available)
    else:
        targets = with_coefficients
        missing = [key for key in with_coefficients if key not in available]
        if missing:
            log_message(f"[WARN] {len(missing)} 个有系数的几何没有点云：" + ", ".join(missing))

    # 库里的 11 个主尺寸（用于逐项核对点云 meta）
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        columns = ", ".join(db.GEOMETRY_LENGTH_KEYS)
        rows = connection.execute(
            f"SELECT geometry_id, {columns}, nose_shape FROM geometry").fetchall()
    finally:
        connection.close()
    dimension_rows = {
        item[0]: {key: item[index + 1] for index, key in enumerate(db.GEOMETRY_LENGTH_KEYS)}
        for item in rows
    }

    log_message(f"点云根：{_display(POINT_CLOUD_ROOT)}")
    log_message(f"采样口径：{args.n_points} 点 / {args.sampler} / seed={args.seed}"
                + (" / 含部件标签" if not args.no_labels else " / 不含部件标签"))
    log_message(f"核对 {len(targets)} 个几何（"
                + ("点云目录下全部" if args.all_clouds else "有系数的那些") + "）")

    header = (f"{'geometry_id':<14}{'点数':>7}{'通道':>5}{'r_max':>8}{'部件':>5}"
              f"{'缓存':>5}  结论")
    print(header)
    print("-" * len(header) + "-" * 6)
    failures = 0
    stats_list = []
    for geometry_id in targets:
        ok, problems, stats = check_geometry(
            geometry_id, row=dimension_rows.get(geometry_id),
            n_points=args.n_points, sampler=args.sampler, seed=args.seed,
            use_labels=not args.no_labels)
        stats_list.append(stats)
        if not ok:
            failures += 1
        print(f"{geometry_id:<14}{stats.get('n_points', 0):>7}"
              f"{stats.get('n_features', 0):>5}"
              f"{stats.get('r_max', 0):>8.3f}{stats.get('parts_present', 0):>5}"
              f"{('是' if stats.get('from_cache') else '否'):>5}  "
              + ("OK" if ok else "FAIL"))
        for problem in problems:
            print(f"    - {problem}")
            if "没有点云" in problem or "缺少" in problem:
                print(f"      {GENERATED_HINT}")

    if args.report:
        payload = {
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "point_cloud_root": str(POINT_CLOUD_ROOT),
            "sampling": {"n_points": args.n_points, "sampler": args.sampler,
                         "seed": args.seed, "use_part_labels": not args.no_labels,
                         "length_scale_m": LENGTH_SCALE_M},
            "database": str(db_path),
            "geometries_checked": len(targets),
            "geometries_with_coefficients": len(with_coefficients),
            "geometries_with_cloud": len(available),
            "failures": failures,
            "stats": stats_list,
        }
        path = Path(args.report)
        if not path.is_absolute():
            path = WORKSPACE_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        log_message(f"报告 -> {_display(path)}")

    if failures:
        log_message(f"结论：{failures} / {len(targets)} 个几何有问题，见上面的明细。")
        return 1
    log_message(f"结论：{len(targets)} 个几何全部可用。")
    return 0


def run_build(args) -> int:
    """把全部几何的点云张量打包成一个 npz（键就是 geometry_id）。"""
    db_path = database_path(args.database)
    dataset = build_dataset(
        db_path, n_points=args.n_points, sampler=args.sampler, seed=args.seed,
        use_labels=not args.no_labels, cache=not args.no_cache)
    out = Path(args.out)
    if not out.is_absolute():
        out = WORKSPACE_ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out, **dataset.clouds)
    summary = dataset.summary()
    log_message(f"已写入 {out}（{len(dataset.clouds)} 个几何，"
                f"每几何 {summary['n_points']} 点 × {summary['n_features']} 通道）")
    if args.report:
        path = Path(args.report)
        if not path.is_absolute():
            path = WORKSPACE_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "bundle": str(out), "database": str(db_path), **summary,
                   "rows": int(len(dataset.frame)),
                   "geometry_ids": dataset.geometry_ids}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        log_message(f"报告 -> {_display(path)}")
    return 0


def plot_sample(geometry_id: str, path: Path, *, n_points: int, sampler: str,
                seed: int, use_labels: bool) -> Path:
    """把采样后的点云画成三视图（侧视 / 轴向 / 3D），按部件着色。

    这是预处理的**目视验收**：采样点太少或采样方式不对时，舵面会先被抽空（舵面只占
    全云的一小部分但面积集中在薄薄一片上），在侧视图里一眼就能看出来。
    坐标轴用英文：matplotlib 默认字体没有中文字形。
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    tensor = load_cloud_tensor(geometry_id, n_points=n_points, sampler=sampler,
                               seed=seed, use_labels=use_labels)
    coords = tensor.values[:, :3] * LENGTH_SCALE_M
    labels = tensor.labels
    names = (tensor.meta.get("part_labels") or {})
    figure = plt.figure(figsize=(15.5, 4.6))

    # 侧视（x-z）与轴向（y-z）：最能看清弹身、舵面与展长
    for position, (first, second, title) in enumerate(
            ((0, 2, "side view (X-Z)"), (1, 2, "axial view (Y-Z)")), start=1):
        axis = figure.add_subplot(1, 3, position)
        for part in sorted(set(labels.tolist())):
            mask = labels == part
            axis.scatter(coords[mask, first], coords[mask, second], s=3, alpha=0.7,
                         label=names.get(str(part), f"part {part}"))
        axis.set_aspect("equal")
        axis.set_xlabel(["x", "y"][position - 1] + " / m")
        axis.set_ylabel("z / m")
        axis.set_title(f"{geometry_id}: {title}")
        axis.grid(alpha=0.3)
        axis.legend(fontsize=7, markerscale=2.5, loc="upper right")
    figure.axes[0].set_title(f"{geometry_id}: side view (X-Z), "
                             f"{len(coords)} pts / {sampler}")

    axis3 = figure.add_subplot(1, 3, 3, projection="3d")
    for part in sorted(set(labels.tolist())):
        mask = labels == part
        axis3.scatter(coords[mask, 0], coords[mask, 1], coords[mask, 2], s=3,
                      alpha=0.7, label=names.get(str(part), f"part {part}"))
    axis3.set_xlabel("x / m")
    axis3.set_ylabel("y / m")
    axis3.set_zlabel("z / m")
    axis3.set_title(f"3D, {n_points} points")
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=DPI)
    plt.close(figure)
    return path


def _display(path) -> str:
    target = Path(path).resolve()
    try:
        return target.relative_to(WORKSPACE_ROOT).as_posix()
    except ValueError:
        return str(target)


# =============================================================================
# 10. 命令行
# =============================================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="点云数据预处理：点云 → 固定点数张量（坐标 + 部件标签 one-hot）")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true",
                      help="核对每个几何的点云能否当输入用（点云 vs 库参数、标签覆盖）")
    mode.add_argument("--out", metavar="NPZ", help="把全部几何的点云张量打包成 npz")
    mode.add_argument("--figure", metavar="GEOMETRY_ID",
                      help="画出该几何采样后的三视图（按部件着色）")
    parser.add_argument("-n", "--n-points", type=int, default=DEFAULT_N_POINTS,
                        help=f"每几何采样点数（默认 {DEFAULT_N_POINTS}）")
    parser.add_argument("--sampler", choices=SAMPLERS, default=DEFAULT_SAMPLER,
                        help=f"采样方式（默认 {DEFAULT_SAMPLER}）")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED,
                        help=f"采样种子（默认 {DEFAULT_SEED}）")
    parser.add_argument("--no-labels", action="store_true",
                        help="不把部件标签拼进通道（只留 3 个坐标通道）")
    parser.add_argument("--no-cache", action="store_true", help="不读也不写采样缓存")
    parser.add_argument("--all-clouds", action="store_true",
                        help="--check 时核对点云目录下的全部几何（默认只核对有系数的）")
    parser.add_argument("--figdir", metavar="DIR",
                        help="--figure 的输出目录；默认 ML_training/artifacts/pc_cache")
    parser.add_argument("--report", metavar="JSON", help="把统计写成 JSON")
    parser.add_argument("--database", help="库文件路径（默认按 db.py 的优先级解析）")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.n_points <= 0:
        raise SystemExit("--n-points 必须是正整数。")
    if not POINT_CLOUD_ROOT.is_dir():
        raise SystemExit(
            f"没有点云目录：{POINT_CLOUD_ROOT}\n"
            "先生成：python DATCOM\\scripts\\05_batch_pointcloud.py --all")
    if args.figure:
        out_dir = Path(args.figdir) if args.figdir else CACHE_ROOT
        if not out_dir.is_absolute():
            out_dir = WORKSPACE_ROOT / out_dir
        path = plot_sample(args.figure, out_dir / f"{args.figure}_sample.png",
                           n_points=args.n_points, sampler=args.sampler,
                           seed=args.seed, use_labels=not args.no_labels)
        log_message(f"已画出 {args.figure} 的采样三视图 -> {_display(path)}")
        return 0
    if args.check:
        return run_check(args)
    return run_build(args)


if __name__ == "__main__":
    raise SystemExit(main())
