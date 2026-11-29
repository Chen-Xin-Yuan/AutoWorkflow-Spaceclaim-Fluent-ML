# -*- coding: utf-8 -*-
"""
低保真设计集：拉丁超立方采样 → 23 列输入表
=================================================
为什么需要这个脚本：库里现有的低保真数据只有 1 个几何 × 4 个工况，在设计空间里等于
一个点，高斯过程回归无从谈起。DATCOM 一次调用约 1.5 s（一个几何 + 一个高度覆盖
全部马赫数 × 攻角），便宜到可以直接铺一个设计集。

设计空间照抄给定文献表 2（Definitions and ranges of shape design variables）：
    只对 8 个舵面尺寸做拉丁超立方采样，单位 m ——
        L_W  [1.2, 1.8]     C_RW [0.1, 0.4]    C_TW [0, 0.09]    B_W [0.1, 0.2]
        L_F  [3.0, 3.2]     C_RF [0.1, 0.4]    C_TF [0, 0.25]    B_F [0.1, 0.3]
    表 2 没给区间的三个尺寸取基准值固定：L_N = 0.49、L = 3.69、D = 0.18。
    舵面翼型段参数表 2 也没有给，固定为库里现有几何的那一套（hex，
    thickness_percent = 4.462、flat_percent = 64.6、le_radius = 0.05），头型 cone。
    于是输入空间是 8 个连续变量 + 3 个工况变量 = 11 维，比"11 个尺寸全自由"的
    17 维好训练得多——这是照表 2 收敛维数带来的直接好处。
    注意 B_W 的上限 0.2 小于基准值 0.23，这是表 2 的原样，不擅自改写。

来流条件同样照抄：Ma = {2.00, 2.04, 2.08, 2.12, 2.16, 2.20}、
    α = {4.0°, 4.5°, 5.0°, 5.5°, 6.0°}，飞行高度第一轮固定 0 m（每个高度值都要多
    一次 DATCOM 调用）。每个几何 6 × 5 = 30 个工况。

逐行校验：每行都送进 `scripts/db.py` 的 `identify_geometry`，让它替我们回答"这一行
导入库时会发生什么" ——
    ① 几何不自洽 → 丢弃（表 2 的区间下 `L_F + C_RF <= L` 恒成立，基本不会触发）；
    ② 被静默钳位 → 丢弃（`C_TW` / `C_TF` 下限是 0，不足 1 mm 会被抬到 1 mm，
       两个不同的设计点会塌成同一个 `geometry_id`）；
    ③ 梢弦不短于根弦 → 丢弃（见下面的 `CHORD_PAIRS`，表 2 没写这条，但下游要求）；
    ④ 通过的行按 6 位小数回填成规范值，再算一次哈希确认稳定。
身份计算只借用纯函数，**本脚本不连库、不改库、不调 DATCOM**；入库与幂等由
`python scripts\\db.py import --table low --file <输出文件>` 负责。

输入：无。设计范围、来流网格、样本量全部在本文件前部的配置区。
输出：`ML_training/artifacts/design/lhs_<tag>.csv`，表头 23 列、utf-8-sig + CRLF，
      与 `data_lib/inputs/low_fidelity.csv` 同构。列顺序直接取 `db.CSV_COLUMNS`，
      本脚本不另维护第二份表头。

用法：
    python ML_training/scripts/01_design_lhs.py                  # 50 几何 × 30 工况
    python ML_training/scripts/01_design_lhs.py --n-geometry 20 --tag probe
    python ML_training/scripts/01_design_lhs.py --seed 7 --out D:\\tmp\\lhs.csv

采样之后的标准流程（三道闸，先在副本库上验证再动主库）：
    python scripts\\db.py import --table low --file ML_training\\artifacts\\design\\lhs_v2.csv --dry-run
    python scripts\\db.py --database <副本库> import --table low --file <同一文件>
    python scripts\\db.py --database <副本库> check
    python scripts\\db.py import --table low --file ML_training\\artifacts\\design\\lhs_v2.csv
    然后 python scripts\\dispatch.py --stage datcom --once（循环到队列空）
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import math
import random
import sys
from pathlib import Path

# =============================================================================
# 1. 输入 / 输出 / 参数配置
# =============================================================================
# 路径全部相对本脚本推导：ML_training/scripts/ → ML_training/ → 仓库根。
# 整个仓库可整体移动 / 改名，不用改任何路径。
SCRIPT_DIR = Path(__file__).resolve().parent
ML_ROOT = SCRIPT_DIR.parent
WORKSPACE_ROOT = ML_ROOT.parent

# 身份与校验复用 scripts/db.py 的纯函数（stdlib，无第三方依赖、无文件读写）：
#     identify_geometry / identify_condition  导入时的同一份入口
#     GEOMETRY_LENGTH_KEYS / FIN_PARAM_KEYS / CSV_COLUMNS   字段顺序的唯一来源
DB_SCRIPTS_DIR = WORKSPACE_ROOT / "scripts"

# ---- 输出 ----
OUTPUT_DIR = ML_ROOT / "artifacts" / "design"
OUTPUT_NAME_TEMPLATE = "lhs_{tag}.csv"
DEFAULT_TAG = "v2"
CSV_ENCODING = "utf-8-sig"       # 与 db.py 的输入表一致，Excel 直接打开不乱码
CSV_NEWLINE = "\r\n"
DECIMALS = 6                     # 与 db.py 的哈希精度一致，多写也没用

# ---- 采样 ----
DEFAULT_N_GEOMETRY = 50          # 50 个几何 × 30 个工况 = 1500 条样本
DEFAULT_SEED = 0
# 拒绝筛选会丢掉一部分点（表 2 区间下只有梢弦 < 1 mm 会被钳位，约 1%），先多抽再筛。
LHS_OVERSAMPLE = 2.0
# 防呆上限：候选点抽到 n_geometry × LHS_OVERSAMPLE × 这个倍数还凑不够就直接报错，
# 说明可行域太窄或范围配错了，不应该继续闷头抽。
MAX_TOTAL_ATTEMPTS_FACTOR = 40

# ---- 固定量：表 2 没给上下限，取基准值（单位 m）----
FIXED_LENGTHS = (
    ("L_N", 0.49),      # 弹头长度
    ("L", 3.69),        # 轴向总长
    ("D", 0.18),        # 弹身直径
)

# ---- 连续设计变量：表 2 给了上下限的 8 个舵面尺寸（单位 m）----
# 照抄表 2，右列注释是表 2 的基准值，用来看采样范围与基准的偏离。
# 注意 B_W 上限 0.2 小于基准 0.23：这是文献原样，不是笔误，别"修"成 0.23。
LENGTH_RANGES = (
    ("L_W", 1.2, 1.8),   # 前舵轴向位置（基准 1.72）
    ("C_RW", 0.1, 0.4),  # 前舵根弦（基准 0.23）
    ("C_TW", 0.0, 0.09),  # 前舵梢弦（基准 0.06）
    ("B_W", 0.1, 0.2),   # 前舵展长（基准 0.23）
    ("L_F", 3.0, 3.2),   # 后舵轴向位置（基准 3.2）
    ("C_RF", 0.1, 0.4),  # 后舵根弦（基准 0.38）
    ("C_TF", 0.0, 0.25),  # 后舵梢弦（基准 0.19）
    ("B_F", 0.1, 0.3),   # 后舵展长（基准 0.22）
)

DESIGN_VARIABLES = LENGTH_RANGES

# ---- 额外的几何可行性约束（表 2 没写，但下游建模与点云要求）----
# 每片舵的侧视是"后缘垂直于弹轴"的直角梯形，前缘后掠量由弦长派生
# （`DATCOM/scripts/04_pointnet_demo.py`：sweep_le ≡ c_root - c_tip）。
# 于是两对弦长不是完全独立：梢弦长于根弦会变成**前掠前缘**，而点云脚本的 24 项自检
# 硬性要求 c_root > c_tip、SpaceClaim 也会为此告警，故采样阶段直接排除，不制造
# "DATCOM 算得出、点云建不出"的几何。
# 前舵本来就不可能违反（C_TW 上限 0.09 < C_RW 下限 0.10）；后舵两区间重叠（0.1–0.4 / 0–0.25），
# 不筛的话约 18% 的候选会被点云脚本判为不合格。
CHORD_PAIRS = (
    ("C_RW", "C_TW"),   # 前舵：根弦 / 梢弦
    ("C_RF", "C_TF"),   # 后舵：根弦 / 梢弦
)

# ---- 固定量：舵面翼型段与头型（文献未列，取库内现有几何的配置）----
FIN_SECTION_TYPE = "hex"
FIN_PARAM_VALUES = (
    ("thickness_percent", 4.462),
    ("flat_percent", 64.6),
    ("le_radius", 0.05),
)
NOSE_SHAPE = "cone"

# ---- 来流条件网格：每个几何的全部工况（文献给定的组合）----
MACH_VALUES = (2.00, 2.04, 2.08, 2.12, 2.16, 2.20)
ALPHA_DEG_VALUES = (4.0, 4.5, 5.0, 5.5, 6.0)
ALTITUDE_M = 0.0                 # 第一轮固定：每个高度值多一次 DATCOM 调用

# ---- 溯源 ----
# `origin` 只有 human / active_learning 两个合法值，拉丁超立方两者都不是；不为它改
# schema，改用 `label` 记来源标签：`<tag>-g<几何序号>-c<工况序号>`。
ORIGIN = "human"
LABEL_TEMPLATE = "{tag}-g{geom:03d}-c{cond:02d}"


# =============================================================================
# 2. 复用库的身份计算
# =============================================================================
def _load_db():
    """导入 scripts/db.py（只取纯函数，不建立任何数据库连接）。"""
    if str(DB_SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(DB_SCRIPTS_DIR))
    import db  # noqa: PLC0415 —— 必须先把脚本目录放进 sys.path
    return db


# =============================================================================
# 3. 拉丁超立方
# =============================================================================
def latin_hypercube(count: int, dims: int, rng: random.Random) -> list[list[float]]:
    """在单位超立方体上抽 `count` 个点：每一维分成 count 层，层序随机、层内均匀。

    分层保证"每个变量的边缘分布都被均匀铺满"，这是拉丁超立方相对纯随机采样的
    全部好处；不保证点在联合空间里均匀，那是正交采样（Sobol）的活，第一轮不必。
    """
    points = [[0.0] * dims for _ in range(count)]
    for axis in range(dims):
        strata = list(range(count))
        rng.shuffle(strata)
        for index in range(count):
            points[index][axis] = (strata[index] + rng.random()) / count
    return points


def _from_unit(point: list[float]) -> dict:
    """单位超立方体上的点 → 设计变量原始值（还没量化、没校验）。"""
    sampled = {
        name: low + (high - low) * unit
        for (name, low, high), unit in zip(DESIGN_VARIABLES, point)
    }
    sampled.update(dict(FIXED_LENGTHS))
    sampled.update(dict(FIN_PARAM_VALUES))
    sampled["fin_section_type"] = FIN_SECTION_TYPE
    sampled["nose_shape"] = NOSE_SHAPE
    return sampled


# =============================================================================
# 4. 校验与规范化（复用导入时的同一份实现）
# =============================================================================
def canonicalize_geometry(raw: dict, db) -> tuple[dict | None, str]:
    """把一份原始参数变成"入库后一定长这样"的规范值。

    Returns
    -------
    (row, "")            通过，row 是 16 个参数（含离散项）的规范值
    (None, 原因)         被拒绝，原因是给终端统计用的短标签
    """
    for name in db.GEOMETRY_LENGTH_KEYS:
        if name not in raw:
            return None, "缺参数"
    try:
        identity = db.identify_geometry(raw)
    except ValueError as exc:
        first = str(exc).strip().splitlines()[0]
        return None, first
    if identity["notes"]:
        # 钳位意味着"你给的数"和"库里的数"不是一回事，宁可丢弃也不要悄悄改
        return None, "被钳位：" + identity["notes"][0]
    params = identity["params"]
    row: dict = {name: params[name] for name in db.GEOMETRY_LENGTH_KEYS}
    for name in db.FIN_PARAM_KEYS[FIN_SECTION_TYPE]:
        row[name] = params[name]
    row["fin_section_type"] = params["fin_section_type"]
    row["nose_shape"] = params["nose_shape"]
    # 弦长关系：梢弦必须短于根弦，否则前缘前掠、点云自检判不合格（见 CHORD_PAIRS）
    for root_key, tip_key in CHORD_PAIRS:
        if not row[root_key] > row[tip_key]:
            return None, f"{tip_key} >= {root_key}（梢弦不短于根弦）"
    again = db.identify_geometry(row)
    if again["geometry_id"] != identity["geometry_id"]:
        # 理论上不会发生；真发生了说明量化与哈希对不上，必须停下来看
        return None, "规范化后哈希不稳定"
    return row, ""


def canonicalize_condition(raw: dict, db) -> dict:
    """工况同理：量化到 6 位小数，保证 CSV 与入库哈希一致。"""
    identity = db.identify_condition(raw)
    params = identity["params"]
    return {name: params[name] for name in db.CONDITION_KEYS}


# =============================================================================
# 5. 采样主流程
# =============================================================================
def build_design(n_geometry: int, seed: int, db) -> tuple[list[dict], dict]:
    """返回 (几何规范值列表, 统计信息)。"""
    rng = random.Random(seed)
    dims = len(DESIGN_VARIABLES)
    total_attempts = int(math.ceil(n_geometry * LHS_OVERSAMPLE))
    limit = n_geometry * MAX_TOTAL_ATTEMPTS_FACTOR
    rejected: dict[str, int] = {}
    kept: list[dict] = []
    seen: set[str] = set()
    duplicates = 0
    attempted = 0

    while len(kept) < n_geometry:
        if attempted >= limit:
            raise SystemExit(
                f"抽了 {attempted} 个候选仍只凑出 {len(kept)} / {n_geometry} 个合格几何。\n"
                "可行域可能太窄（先看下面的拒绝原因统计），要么放宽 LENGTH_RANGES，"
                "要么调小 --n-geometry。"
            )
        chunk = max(1, min(total_attempts, limit - attempted))
        for point in latin_hypercube(chunk, dims, rng):
            attempted += 1
            row, reason = canonicalize_geometry(_from_unit(point), db)
            if row is None:
                rejected[reason] = rejected.get(reason, 0) + 1
                continue
            identity = db.identify_geometry(row)
            if identity["geometry_id"] in seen:
                duplicates += 1
                continue
            seen.add(identity["geometry_id"])
            kept.append(row)
            if len(kept) >= n_geometry:
                break

    stats = {
        "attempted": attempted,
        "accepted": len(kept),
        "duplicates": duplicates,
        "rejected": rejected,
    }
    return kept, stats


def build_rows(geometries: list[dict], db, tag: str) -> list[dict]:
    """几何 × 工况展开成输入表的行。"""
    conditions = []
    for mach in MACH_VALUES:
        for alpha in ALPHA_DEG_VALUES:
            conditions.append(canonicalize_condition(
                {"mach": mach, "alpha_deg": alpha, "altitude_m": ALTITUDE_M}, db))
    rows = []
    for geometry_index, geometry in enumerate(geometries):
        for condition_index, condition in enumerate(conditions):
            row = dict(geometry)
            row.update(condition)
            row["origin"] = ORIGIN
            row["label"] = LABEL_TEMPLATE.format(
                tag=tag, geom=geometry_index, cond=condition_index)
            rows.append(row)
    return rows


# =============================================================================
# 6. 写盘
# =============================================================================
def format_number(value: float) -> str:
    """6 位小数后去掉尾零：0.49 写 `0.49` 而不是 `0.490000`，但精度一位不丢。"""
    text = f"{float(value):.{DECIMALS}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def format_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    return format_number(value)


def write_table(path: Path, rows: list[dict], db) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=CSV_ENCODING, newline="") as handle:
        writer = csv.writer(handle, lineterminator=CSV_NEWLINE)
        writer.writerow(db.CSV_COLUMNS)
        for row in rows:
            writer.writerow([format_cell(row.get(column)) for column in db.CSV_COLUMNS])


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


# =============================================================================
# 7. 命令行
# =============================================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="低保真设计集：拉丁超立方采样 → 23 列输入表（不碰库、不调 DATCOM）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "输出可直接喂给导入命令：\n"
            "  python scripts\\db.py import --table low --file <输出文件> --dry-run\n"
            "  python scripts\\db.py import --table low --file <输出文件>\n"
            "先 --dry-run，再在副本库上真导入并 check，最后才动主库。"
        ),
    )
    parser.add_argument("--n-geometry", type=int, default=DEFAULT_N_GEOMETRY,
                        help=f"要采多少个合格几何（默认 {DEFAULT_N_GEOMETRY}）")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED,
                        help=f"随机种子（默认 {DEFAULT_SEED}）；同种子同输出")
    parser.add_argument("--tag", default=DEFAULT_TAG,
                        help=f"标签，进文件名与 label 列（默认 {DEFAULT_TAG}）")
    parser.add_argument("--out", default=None,
                        help=f"输出文件；默认 {OUTPUT_DIR}\\lhs_<tag>.csv")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.n_geometry <= 0:
        raise SystemExit("--n-geometry 必须是正整数。")
    db = _load_db()
    geometries, stats = build_design(args.n_geometry, args.seed, db)
    rows = build_rows(geometries, db, args.tag)

    out = Path(args.out) if args.out else OUTPUT_DIR / OUTPUT_NAME_TEMPLATE.format(tag=args.tag)
    if not out.is_absolute():
        out = WORKSPACE_ROOT / out
    write_table(out, rows, db)

    n_condition = len(MACH_VALUES) * len(ALPHA_DEG_VALUES)
    condition_ids = {db.identify_condition(
        {"mach": row["mach"], "alpha_deg": row["alpha_deg"],
         "altitude_m": row["altitude_m"]})["condition_id"] for row in rows}
    acceptance = stats["accepted"] / stats["attempted"] * 100 if stats["attempted"] else 0.0

    print(f"[INFO] 设计变量 : {len(DESIGN_VARIABLES)} 个连续舵面尺寸"
          f"（{' / '.join(name for name, _, _ in LENGTH_RANGES)}）")
    print(f"[INFO] 固定尺寸 : " + "、".join(f"{name}={value:g}" for name, value in FIXED_LENGTHS)
          + f"；翼型段 {FIN_SECTION_TYPE} "
          + "、".join(f"{name}={value:g}" for name, value in FIN_PARAM_VALUES)
          + f"；头型 {NOSE_SHAPE}")
    print(f"[INFO] 采样     : 拉丁超立方 seed={args.seed}，"
          f"抽 {stats['attempted']} 个候选，接受 {stats['accepted']} 个（{acceptance:.1f}%）")
    if stats["duplicates"]:
        print(f"[INFO] 重复丢弃 : {stats['duplicates']} 个（量化后塌成同一 geometry_id）")
    if stats["rejected"]:
        print(f"[INFO] 拒绝原因 : 共 {sum(stats['rejected'].values())} 个")
        for reason, count in sorted(stats["rejected"].items(),
                                    key=lambda item: -item[1])[:4]:
            print(f"         {count:>5} × {reason}")
    print(f"[INFO] 几何     : {len(geometries)} 个（geometry_id 全部唯一）")
    print(f"[INFO] 工况     : {n_condition} 个 × {len(condition_ids)} 个唯一 condition_id"
          f"（Ma {MACH_VALUES[0]:g}–{MACH_VALUES[-1]:g} 共 {len(MACH_VALUES)} 档 × "
          f"alpha {len(ALPHA_DEG_VALUES)} 档，高度 {ALTITUDE_M:g} m）")
    print(f"[INFO] 输出     : {out}")
    print(f"[INFO]            {len(rows)} 行 × {len(db.CSV_COLUMNS)} 列"
          f"，{out.stat().st_size} 字节，sha256[:16]={sha256_of(out)}")
    print("[INFO] 下一步   : python scripts\\db.py import --table low --file "
          f"{out.relative_to(WORKSPACE_ROOT) if out.is_relative_to(WORKSPACE_ROOT) else out} --dry-run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
