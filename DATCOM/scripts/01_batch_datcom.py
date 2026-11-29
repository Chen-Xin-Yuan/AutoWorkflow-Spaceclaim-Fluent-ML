# -*- coding: utf-8 -*-
"""
README 参数 → Missile DATCOM 气动计算自动化脚本
================================================
数据来源（默认直接读库，不落任何中间表）：库里的 `datcom_task ⋈ geometry ⋈
      condition`，一行一个工况。同一个 geometry_id、同一个 altitude_m 的各行合成
      一次 DATCOM 调用；马赫数和攻角只取库里有的组合。`--geometry-id` / `--altitude`
      / `--condition-id` 用来收窄范围——派发器就靠 `--condition-id` 保证只算它刚领走
      的那几条。本脚本对库**只 SELECT，从不写**；取数前核对 `meta.schema_version`
      与 `scripts/db.py` 的 `SCHEMA_VERSION`，不一致就拒绝运行。
      `--input <csv>` 是备用入口：改读外部输入表（表头同 `db.py export --format
      cases-csv` 的导出），供要跑一份固定快照、或暂时没有库时使用。
      `--demo` 与 --params / --mach / --alpha / --alt 用 scripts/demo_cases.py 里
      固定的演示几何与来流，既不读库也不读表，只用于改码后的冒烟与快速对比。
输出：data_lib/runs/low/<geometry_id>/。datcom.exe 运行时的工作目录是
      data_lib/runs/low/.work，里面仍用 for005.dat、for006.dat、for022.dat。
      算例写完后，这些文件改名为 <geometry_id>_for005.dat 等。同一批的全部工况
      系数写进 <run_id>/run.json 的 conditions 段：库里按工况回填 `datcom_task`，
      审核也按它逐条比对。**不再另写一张 <geometry_id>_aero_coefficients.csv** ——
      那些系数就是库里的 CL / CD / CM，CSV 只是重复一份。

用法：
    python 01_batch_datcom.py                       # 读库，算库里的全部低保真任务
    python 01_batch_datcom.py --list                # 只看算例与工况组合（不写盘）
    python 01_batch_datcom.py --dry-run             # 只生成 for005.dat 不调用 datcom
    python 01_batch_datcom.py --geometry-id g48ee1449b30c          # 只算这个几何
    python 01_batch_datcom.py --geometry-id g48ee1449b30c --altitude 0
    python 01_batch_datcom.py --input cases.csv     # 改读外部输入表（--input 与库互斥）
    python 01_batch_datcom.py --demo                 # 用 demo_cases.py 的演示参数
    python 01_batch_datcom.py --demo --mach 2.0 2.2 --alpha 4.0 6.0 --alt 5000

几何参数（11 项，单位 m，字段名与 README / 建模程序一致）：
    L_N  鼻锥长度            L   轴向总长          D   机身直径
    L_W  前舵轴向位置（弹尖到舵根前缘）  C_RW 前舵根弦  C_TW 前舵梢弦  B_W 前舵展长
    L_F  后舵轴向位置                  C_RF 后舵根弦  C_TF 后舵梢弦  B_F 后舵展长

不进库的设计数据（鼻锥头型、舵面翼型、舵面布局、基准几何）集中在
scripts/missile_spec.py 前部的配置区，点云脚本 04 共用同一份。

DATCOM 建模约定（改动前务必读）：
    1. DATCOM 输入用英寸（DIM IN），脚本内部一律用 m 计算，写卡片时换算。
    2. 弹体 = 头锥 + 等直径圆柱段：LNOSE = L_N, DNOSE = D,
       LCENTR = L - L_N, DCENTR = D。头型由 missile_spec.py 顶部的 NOSE_SHAPE
       决定，写进 $AXIBOD 的 TNOSE 卡片（OGIVE = 切线卵形 / CONE = 直线圆锥）。
       实测：不写 TNOSE 时 DATCOM 默认就是切线卵形，不是圆锥；写成 CONIC 会
       直接 FATAL ERROR，名字只能是 OGIVE / CONE。点云脚本用同一个头型建母线。
    3. 每个十字舵建模为 4 片舵（NPANEL = 4），PHIF 在 "+" 布局下为
       0/90/180/270，"x" 布局为 45/135/225/315。
    4. 翼面梯形：SSPAN 为距弹轴的回转半径站（根部 = D/2，梢部 = D/2 + 展长），
       CHORD 为对应站的弦长，XLE 为舵根前缘轴向位置。
    5. SWEEP 卡片**以后缘为基准**（实测，用 for022.dat 反推）：梢部后缘 =
       根部后缘 + 展长 × tan(SWEEP)，梢弦长度不变。所以后缘对齐
       （LE_MODE = trailing_aligned）时 SWEEP 写 0；前缘对齐 / 对称写负角度，
       由 _fin_sweep_card_deg 自动换算。
    6. DATCOM 会写出 Tecplot ASCII 的几何外形文件 for022.dat（单位英尺，含
       FUSELAGE 与每个舵面 4 片的 FINSET 区）。脚本把它拷进算例目录，并用它
       反查建模是否正确 —— 这比只看输入卡片更硬。
    7. 参考量按导弹惯例取机身横截面与直径：SREF = π(D/2)²，LREF = D，
       力矩参考点 XCG 默认取 L/2（可用 missile_spec.XCG_M 覆盖）。
    8. STA 固定写 1.0：本机 DATCOM 03/11 在第二个舵面组 STA=2.0 时会
       直接终止且不输出任何结果（已实测），所以两个舵面组都写 1.0。
    9. 舵面翼型是对称截面，类型和三个参数定义在 scripts/missile_spec.py 前部的
       1.2 配置区：默认六边形（SECTYP = HEX，LER/ZUPPER/LMAXU/LFLATU 四个数组
       直接写进 $FINSET，文件末尾不再有 NACA 卡）；也可以切成 NACA 四位数
       （SECTYP = NACA，截面写在末尾的 NACA-1-4-... 控制卡上）。两套舵面共用同一截面，
       点云脚本导入同一份参数。

运行产物（`data_lib/runs/low/<geometry_id>/`）逐个文件列在 README「一、核心工作目录」的
表里，这里不再重复维护第二份清单；本脚本只负责生成卡片、调用 datcom.exe、解析系数、
写运行记录与参数快照，几何核对产物由 scripts/report.py 生成。
同一 geometry_id 的另一次高度会覆盖按几何命名的归档，`<run_id>/run.json` 按批次保留。
输出哪几个系数由顶部 OUTPUT_COEFFICIENTS 决定（默认只要 CL / CD / CM）。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

from datcom_spec import (
    DATCOM_LOG_NAME, FIN_DISPLAY_NAME, FOR005_NAME, FOR006_NAME,
    FOR022_NAME, GEOMETRY_CN_NAMES, INPUT_REDIRECT, M_TO_FT,
    M_TO_IN, PARAMS_NAME, REQUIRED_GEOMETRY_KEYS, SHAPE_COLUMNS, WORK_SUBDIR,
    archived_filename, normalize_geometry,
)

# 第三方依赖集中在这一段：pandas（系数表）、numpy（missile_spec 的翼型段方程）、
# matplotlib（report.py 的几何核对图）。缺包时给"换解释器"的提示而不是裸 traceback——
# 本机 PATH 里的 Python 3.13 装了这三个，而工作区的虚拟环境（如
# multiagents_workbench\.venv）并不带科学计算栈。
THIRD_PARTY_MODULES = ("pandas", "numpy", "matplotlib")

try:
    import pandas as pd

    from missile_spec import (
        BASELINE_GEOMETRY, CRUCIFORM_COUNT, FIN_PHASE, FIN_SECTION, LE_MODE,
        XCG_M, fin_roll_angles, make_fin_section, resolve_nose_shape,
    )
    from report import (
        append_coefficient_check, append_tecplot_geometry_check, check_tecplot_geometry,
        parse_tecplot_geometry, print_geometry_brief, write_geometry_outputs,
    )
except ModuleNotFoundError as exc:
    missing = exc.name or "?"
    raise SystemExit(
        f"缺少模块 {missing}：DATCOM 算例脚本需要 "
        + " / ".join(THIRD_PARTY_MODULES) + "。\n"
        f"当前解释器：{sys.executable}\n"
        "请换用装了这些包的 Python（PATH 里的 3.13），或退出当前虚拟环境后重跑；"
        "若缺的是 datcom_spec / missile_spec / report，则是脚本目录里的文件丢失。"
    ) from exc

# =============================================================================
# 1. 用户配置区
# =============================================================================
# 项目根目录由本脚本所在位置(scripts\)自动推导 = scripts 的上一级。
# 整个项目文件夹可整体移动 / 改名，无需修改任何路径配置。
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# datcom.exe 与历史输入模板同目录（模板只读，脚本从不改写它）
DATCOM_EXE = os.path.join(PROJECT_ROOT, "datcom_bin", "datcom.exe")

# 结果根目录：每个几何保存到 <结果根>\<geometry_id>\。
# datcom.exe 运行当下的协议文件放在 <结果根>\.work\，算完后不留在算例目录。
# 默认 = 工作区 data_lib/runs/low。换位置只改这一行。
WORKSPACE_ROOT = os.path.dirname(PROJECT_ROOT)
RESULT_ROOT = os.path.join(WORKSPACE_ROOT, "data_lib", "runs", "low")

# ---- 数据来源：默认读库 ----
# 行来自 `datcom_task ⋈ geometry ⋈ condition`，一行一个工况；同一个 geometry_id 加
# 同一个 altitude_m 合成一次调用。库路径复用 scripts/db.py 的解析顺序
# （`--database` > 环境变量 `MISSILE_DB` > `workspace.json` > 默认相对路径），这里不重复
# 维护第二份默认值。本脚本对库只 SELECT，从不写；取数前核对 schema 版本。
DB_SCRIPTS_DIR = os.path.join(WORKSPACE_ROOT, "scripts")
# 备用入口 `--input <csv>` 的必填列；可多带翼型/头型列（SHAPE_COLUMNS，缺列用默认值）。
# 输出：RESULT_ROOT/<geometry_id>/；中间文件：RESULT_ROOT/WORK_SUBDIR/。
# 演示入口（--demo 及其 --params / --mach / --alpha / --alt）用的是
# scripts/demo_cases.py 里的固定几何与来流，既不读库也不读表。
MASTER_TABLE_COLUMNS = (
    "geometry_id", "condition_id",
    "L_N", "L", "D", "L_W", "C_RW", "C_TW", "B_W",
    "L_F", "C_RF", "C_TF", "B_F",
    "Ma", "alpha_deg", "altitude_m",
)
# 完整表头 = 必填列 + 可选的翼型/头型列（缺了就用 missile_spec.py 的默认值）
TABLE_COLUMNS = MASTER_TABLE_COLUMNS + SHAPE_COLUMNS

# 每批运行写一份运行记录，位置是 <结果根>/<geometry_id>/<run_id>/run.json。
# run_id 三段式：<geometry_id>__<condition_id>__<时间戳>；DATCOM 一个批次覆盖多个工况，
# 所以中段写 shared。数据库的 datcom_task.run_id 用的就是这同一个值。
RUN_MANIFEST_NAME = "run.json"
RUN_ID_SEPARATOR = "__"
SHARED_CONDITION_ID = "shared"


# 单算例超时（秒）。一次 30 个工况通常几秒到几十秒。
TIMEOUT_SECONDS = 300


# -----------------------------------------------------------------------------
# 1.1 不进库的外形数据（定义在 scripts/missile_spec.py，一般不用改）
# -----------------------------------------------------------------------------
# 鼻锥头型、锥顶倒角、舵面翼型三参数、舵面布局、基准几何都在 missile_spec.py 前部
# 的配置区，点云脚本 04 共用同一份，改那一处两边同时生效。
# 本脚本只在 import 处引用，不在这里维护第二份默认值：
#     from missile_spec import (BASELINE_GEOMETRY, CRUCIFORM_COUNT, FIN_PHASE,
#                               FIN_SECTION, LE_MODE, NOSE_SHAPE, XCG_M, ...)
# 想换头型（ogive / cone）、翼型（HEX / NACA）、对齐方式或基准几何，
# 请直接改 missile_spec.py。

# -----------------------------------------------------------------------------
# 1.2 输出内容配置（系数表不落盘，列名用中文，写进 run.json 时仍可读）
# -----------------------------------------------------------------------------
# 要记录的系数：(DATCOM 输出列名, 中文列名)。这些系数进 <run_id>/run.json 的
# conditions 段，再由 db.py record-review 按工况写进 `datcom_task`。默认只要升力 /
# 阻力 / 俯仰力矩；想要更多在这里加一行即可（列名见 for006.dat 表头），例如
# ("CNA", "升力系数斜率CNA")、("XCP", "压心位置XCP")。
# 注：滚转力矩 CLL、偏航力矩 CLN 在无侧滑的对称来流下恒为 0，故默认不记录。
OUTPUT_COEFFICIENTS = (
    ("CL", "升力系数CL"),
    ("CD", "阻力系数CD"),
    ("CM", "俯仰力矩系数CM"),
)

# 来流输入参数在系数表里的中文列名
FLOW_COLUMN_NAMES = {
    "mach": "马赫数",
    "alpha": "攻角(度)",
    "alt": "飞行高度(m)",
}

# =============================================================================
# 2. 常量与内部命名
# =============================================================================

MIN_TIP_CHORD_M = 0.001          # 梢弦下限，与建模程序一致（0 会退化）


# 舵面翼型**不**进系数表、也不进 case_params.json：翼型由 scripts/missile_spec.py
# 顶部 1.2 节固定（HEX / NACA 与各自三个参数），同一个 geometry_id 的所有工况共用
# 一副截面。暂时不在产物里记录翼型参数；要知道某批系数用的哪套截面，看运行时
# 控制台打印的「翼型: ...」或当时的 missile_spec.py 配置。


# 解析结果的内部列顺序（CSV 只输出 OUTPUT_COEFFICIENTS 里列出的系数）
PREFERRED_COLUMNS = [
    "MACH", "ALPHA",
    "CN", "CM", "CA", "CY", "CLN", "CLL",
    "CL", "CD", "CL_CD", "XCP",
    "CNA", "CMA", "CYB", "CLNB", "CLLB",
    "CNQ", "CMQ", "CAQ", "CNAD", "CMAD",
    "CYR", "CLNR", "CLLR", "CYP", "CLNP", "CLLP",
]

# DATCOM 输出表头 -> CSV 列名（其余按 [_norm_column] 规范化）
COLUMN_ALIASES = {
    "X-C.P.": "XCP",
    "XC.P.": "XCP",
    "CL/CD": "CL_CD",
}


# =============================================================================
# 3. 几何参数校验与 DATCOM 卡片生成
# =============================================================================

def _num(value):
    """
    把 Python 数值格式化成 DATCOM 自由格式文本。

    两点要求来自实测：
    1. DATCOM 03/11 对 ``ALPHA = 4,4.5,5`` 这类不带小数点的整数会报语法错误，
       所以所有数值都必须带小数点（4 -> 4.0）。
    2. 本机 datcom.exe 对过长的数字串（例如 ``3.543307087``）会在内部几何
       计算里报 ``run-time error M6201: sqrt DOMAIN`` 且完全不输出结果；
       统一保留 5 位小数（英寸下 0.25 µm，远小于建模精度）可稳定复现结果。
    """
    number = float(value)
    if number != 0.0 and abs(number) < 1e-5:
        # 极小的非零量保留有效数字，避免被截成 0
        return f"{number:.10f}".rstrip("0")
    return f"{number:.5f}"


def _num_list(values):
    """把数值序列格式化成 ``a,b,c`` 的 DATCOM 数组写法。"""
    return ",".join(_num(v) for v in values)

def _fin_le_offset(chord_root, chord_tip, le_mode):
    """按前后缘对齐方式，返回梢弦前缘相对根弦前缘的轴向偏移（m）。"""
    if le_mode == "trailing_aligned":
        return chord_root - chord_tip
    if le_mode == "leading_aligned":
        return 0.0
    if le_mode == "symmetric":
        return (chord_root - chord_tip) / 2.0
    raise ValueError(
        f"不支持的 le_mode {le_mode!r}，仅支持 trailing_aligned / leading_aligned / symmetric。"
    )


def _fin_le_sweep_deg(chord_root, chord_tip, span, le_mode):
    """舵面真实前缘后掠角（度，正值后掠）—— 报告与示意图用。"""
    offset = _fin_le_offset(chord_root, chord_tip, le_mode)
    return math.degrees(math.atan2(offset, span))


def _fin_sweep_card_deg(chord_root, chord_tip, span, le_mode):
    """
    计算 $FINSET 的 SWEEP 卡片值（度）。

    实测约定（本机 DATCOM REV 03/11，用 for022.dat 的 Tecplot 几何输出反推）：
    DATCOM 的 SWEEP 是**以后缘为基准**的旋转量 ——
        梢部后缘 = 根部后缘 + 展长 × tan(SWEEP)，梢弦长度不变，
    也就是说 SWEEP = 0 得到的是"后缘对齐"的梯形舵面，而不是"前缘对齐"。

    设 le_mode 要求的梢前缘相对根前缘轴向偏移为 offset，DATCOM 实际画出来的偏移是
        (C_root - C_tip) + 展长 × tan(SWEEP)，
    因此
        tan(SWEEP) = (offset - (C_root - C_tip)) / 展长。

    实测数据（C_root = 0.23 m, C_tip = 0.06 m, 展长 = 0.23 m, 根部后缘 1.95 m）：
        SWEEP = 0      -> 梢部 X = 1.89 ~ 1.95 m（后缘对齐，符合预期）
        SWEEP = 36.47  -> 梢部 X = 2.06 ~ 2.12 m（多扫了一段）
        SWEEP = 45     -> 梢部 X = 2.12 ~ 2.18 m
        SWEEP = 60     -> 梢部 X = 2.29 ~ 2.35 m
    """
    base_offset = chord_root - chord_tip          # SWEEP = 0 时的梢前缘偏移
    desired = _fin_le_offset(chord_root, chord_tip, le_mode)
    return math.degrees(math.atan2(desired - base_offset, span))


def _section_params(section):
    """把截面对象摊成 {种类, 参数}，写进 run.json 与几何核对报告。

    注意 DATCOM 卡片只保留 0.01% 的格点（`HexSection` / `NacaSection` 都会四舍五入），
    所以这里记的是**实际写进卡片的值**，可能与数据库里的 6 位小数差 0.01 以内。
    """
    params = {"thickness_percent": float(section.thickness_percent)}
    if hasattr(section, "flat_percent"):
        params["flat_percent"] = float(section.flat_percent)
        params["le_radius"] = float(section.le_radius)
        return "hex", params
    params["le_radius_index"] = int(section.le_radius_index)
    params["max_thickness_tenths"] = int(section.max_thickness_tenths)
    return "naca", params


def build_for005(geometry, mach_list, alpha_list, altitude_m,
                 xcg_m=None, le_mode=LE_MODE, fin_phase=FIN_PHASE,
                 cruciform_count=CRUCIFORM_COUNT, section=None, nose=None):
    """
    按几何参数与来流条件生成完整的 for005.dat 文本。

    翼型与鼻锥头型可以按算例覆盖（数据库是唯一真相源）：`section` 是
    `missile_spec.make_fin_section(...)` 的返回值，`nose` 是 `resolve_nose_shape(...)`
    的返回值；不传时用 `missile_spec.py` 配置区的默认值。

    Parameters
    ----------
    geometry : dict
        11 个主尺寸（m），已通过 normalize_geometry。
    mach_list, alpha_list : list[float]
        马赫数列表（无量纲）与攻角列表（度），取全部组合。
    altitude_m : float
        飞行高度（m），DATCOM 的 ALT 卡片按英尺写入。
    xcg_m : float | None
        力矩参考点（m），None 取 L/2。
    section, nose :
        舵面截面对象与头型对象，None 取 `missile_spec.py` 的默认值。

    Returns
    -------
    (text, meta) : text 为 for005.dat 全文；meta 记录本次实际使用的换算结果。
    """
    if not mach_list:
        raise ValueError("马赫数列表不能为空。")
    if not alpha_list:
        raise ValueError("攻角列表不能为空。")

    section = FIN_SECTION if section is None else section
    nose = resolve_nose_shape() if nose is None else nose

    g = geometry
    radius = g["D"] / 2.0
    xcg = g["L"] / 2.0 if xcg_m is None else float(xcg_m)
    if not 0.0 <= xcg <= g["L"]:
        raise ValueError(f"力矩参考点 XCG ({xcg:g} m) 必须在 0 与 L ({g['L']:g} m) 之间。")

    sref_m2 = math.pi * radius ** 2
    lref_m = g["D"]
    alt_ft = altitude_m * M_TO_FT
    phif = fin_roll_angles(fin_phase, cruciform_count)

    lines = []
    # ---- $FLTCON：马赫数 / 攻角 / 高度 ----
    lines += [
        "$FLTCON",
        f" NALPHA = {_num(len(alpha_list))},",
        f" ALPHA = {_num_list(alpha_list)},",
        f" NMACH = {_num(len(mach_list))},",
        f" MACH = {_num_list(mach_list)},",
        # 每个马赫数必须配一组大气条件，否则 DATCOM 不输出结果
        f" ALT = {_num_list([alt_ft] * len(mach_list))},",
        "$END",
    ]
    # ---- $REFQ：参考面积 / 参考长度 / 力矩参考点 ----
    # LREF 是 Missile DATCOM 的参考长度变量名（CBAR 会被判为未知变量）
    lines += [
        "$REFQ",
        f" SREF = {_num(sref_m2 * M_TO_IN ** 2)},",
        f" LREF = {_num(lref_m * M_TO_IN)},",
        f" XCG = {_num(xcg * M_TO_IN)},",
        "$END",
    ]
    # ---- $AXIBOD：头锥（TNOSE 决定卵形/圆锥）+ 等直径圆柱段 ----
    lines += [
        "$AXIBOD",
        f" LNOSE = {_num(g['L_N'] * M_TO_IN)},",
        f" DNOSE = {_num(g['D'] * M_TO_IN)},",
        f" LCENTR = {_num((g['L'] - g['L_N']) * M_TO_IN)},",
        f" DCENTR = {_num(g['D'] * M_TO_IN)},",
        nose.card_line(),
        "$END",
    ]

    def fin_block(index, le_m, chord_root, chord_tip, span_m):
        """
        生成一个舵面组（前十字舵 / 后十字舵）的 $FINSET 块。

        同时返回该组的派生几何 detail，供几何核对报告 / 三视图使用
        （全部为 m / 度，与输入口径一致）。
        """
        sweep = _fin_sweep_card_deg(chord_root, chord_tip, span_m, le_mode)
        le_sweep = _fin_le_sweep_deg(chord_root, chord_tip, span_m, le_mode)
        tip_le = le_m + _fin_le_offset(chord_root, chord_tip, le_mode)
        block = [
            f"$FINSET{index}",
            section.sectyp_line(),
            f" NPANEL = {_num(cruciform_count)},",
            f" PHIF = {_num_list(phif)},",
            f" XLE = {_num(le_m * M_TO_IN)},",
            f" SSPAN = {_num(radius * M_TO_IN)},{_num((radius + span_m) * M_TO_IN)},",
            f" CHORD = {_num(chord_root * M_TO_IN)},{_num(chord_tip * M_TO_IN)},",
            f" SWEEP = {_num(sweep)},",
            # 本机 DATCOM 对第二组 STA=2.0 会直接终止且无输出，固定写 1.0
            " STA = 1.0,",
        ]
        # 六边形截面的四个参数数组写在这里；NACA 截面返回空，截面走文件末尾的控制卡。
        for name, values in section.finset_extra_items():
            block.append(f" {name} = {_num_list(values)},")
        block.append("$END")
        detail = {
            "name": FIN_DISPLAY_NAME.get(index, f"舵面{index}"),
            "set_index": index,
            "xle_m": le_m,
            "root_le_m": le_m,
            "root_te_m": le_m + chord_root,
            "tip_le_m": tip_le,
            "tip_te_m": tip_le + chord_tip,
            "root_chord_m": chord_root,
            "tip_chord_m": chord_tip,
            "span_m": span_m,
            "sweep_deg": le_sweep,           # 真实前缘后掠角（几何量）
            "sweep_card_deg": sweep,         # 写进 SWEEP 卡片的值（后缘为基准）
            "root_radius_m": radius,
            "tip_radius_m": radius + span_m,
            # 单片外露平面面积（梯形），四片合计算 4 倍
            "panel_area_m2": (chord_root + chord_tip) / 2.0 * span_m,
        }
        return block, detail

    front_block, front_fin = fin_block(
        1, g["L_W"], g["C_RW"], g["C_TW"], g["B_W"])
    rear_block, rear_fin = fin_block(
        2, g["L_F"], g["C_RF"], g["C_TF"], g["B_F"])
    front_fin.update({"pos_key": "L_W", "root_key": "C_RW",
                      "tip_key": "C_TW", "span_key": "B_W"})
    rear_fin.update({"pos_key": "L_F", "root_key": "C_RF",
                     "tip_key": "C_TF", "span_key": "B_F"})
    lines += front_block + rear_block
    # ---- $EXPR / 控制卡 ----
    lines += [
        "$EXPR",
        " CONF = BODY,",
        "$END",
        "DERIV DEG",   # 导数按“每度”输出
        "DIM IN",      # 长度单位英寸
        "DAMP",        # 输出动导数
        "SAVE",
    ]
    # NACA 截面的翼型控制卡放在所有控制卡之后；六边形截面的参数已经写进 $FINSET，
    # 这一步返回空列表。
    lines += section.control_cards()
    text = "\n".join(lines) + "\n"

    fin_kind, fin_params = _section_params(section)
    meta = {
        "geometry_m": dict(g),
        "flow": {
            "mach": [float(m) for m in mach_list],
            "alpha_deg": [float(a) for a in alpha_list],
            "altitude_m": float(altitude_m),
            "altitude_ft": alt_ft,
        },
        "reference": {
            "sref_in2": sref_m2 * M_TO_IN ** 2,
            "sref_m2": sref_m2,
            "lref_in": lref_m * M_TO_IN,
            "lref_m": lref_m,
            "xcg_m": xcg,
        },
        "derived": {
            "fin_phase": fin_phase,
            "panels_per_fin_set": cruciform_count,
            "phif_deg": phif,
            "le_mode": le_mode,
            "body_radius_m": radius,
            # 头型：DATCOM 的 TNOSE 卡片值 + 中文名，核对报告与参数快照都引用这里
            "nose_shape": {
                "key": nose.key,
                "cn_name": nose.cn_name,
                "datcom_token": nose.datcom_token,
                "label": nose.label(),
            },
            # 舵面翼型：哪一套截面（hex / naca）与三个参数。01 按它写卡，审核按它比对，
            # 所以必须写进 run.json —— 否则"这批系数用的哪种翼型"就没有一手记录。
            "fin_section": {
                "kind": fin_kind,
                "params": fin_params,
                "describe": section.describe(),
            },
            "fins": [front_fin, rear_fin],
        },
    }
    return text, meta


def extract_error_hints(result_text, limit=6):
    """从 DATCOM 原始输出中抓取错误/警告行，用于 0 结果时的调试提示。"""
    hints = []
    for ln in result_text.splitlines():
        s = ln.strip()
        if not s:
            continue
        if re.search(r"CASE ERROR|ERROR \*\*|^\s*\* WARNING \*|CONERR|INPUT ERROR|FATAL",
                     ln, re.IGNORECASE):
            hints.append(s[:160])
        if len(hints) >= limit:
            break
    return hints


# =============================================================================
# 4. DATCOM 调用
# =============================================================================

def write_input_redirect(case_dir, input_name=FOR005_NAME):
    """
    在运行目录生成临时 _input.txt（内容 b"for005.dat\\r\\n"），
    用于 shell 重定向，模拟人工在控制台输入文件名后回车。
    """
    input_path = os.path.join(case_dir, INPUT_REDIRECT)
    with open(input_path, "wb") as f:
        f.write(f"{input_name}\r\n".encode("ascii"))
    return input_path


def run_datcom(exe_path, work_dir, timeout):
    """
    以 work_dir 为工作目录调用 datcom.exe（shell 文件重定向）。

    老式 Fortran 程序必须用重定向，不能 text=True 或直接写 stdin。

    Returns
    -------
    subprocess.CompletedProcess
    """
    input_path = os.path.join(work_dir, INPUT_REDIRECT)
    cmd = f'"{exe_path}" < "{input_path}"'

    print(f"[INFO] 执行命令: {cmd}")
    print(f"[INFO] 工作目录: {work_dir}")

    try:
        result = subprocess.run(
            cmd,
            shell=True,
            cwd=work_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"DATCOM 运行超时（>{timeout} 秒）") from exc

    # 老式 Windows Fortran 程序常用 gbk 编码；errors='ignore' 防解码崩溃
    stdout_text = result.stdout.decode("gbk", errors="ignore")
    stderr_text = result.stderr.decode("gbk", errors="ignore")

    if stderr_text.strip():
        print(f"[WARN] datcom stderr: {stderr_text.strip()[:300]}")
    elif result.returncode != 0:
        print(f"[WARN] datcom 返回码 {result.returncode}（老版本程序常见，以输出文件为准）")
    return result, stdout_text, stderr_text


def read_result_file(work_dir):
    """
    读取 DATCOM 结果文件 for006.dat。

    Returns
    -------
    tuple (file_path, text) 或 (None, None)
    """
    path = os.path.join(work_dir, FOR006_NAME)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return path, f.read()
    return None, None


# =============================================================================
# 5. 结果解析
# =============================================================================

_HEADER_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9_\-\./]*$")
_MACH_LINE = re.compile(r"MACH\s*(?:NO)?\s*=\s*([0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?)",
                        re.IGNORECASE)


def _is_number(text):
    try:
        float(text)
        return True
    except (TypeError, ValueError):
        return False


def _norm_column(name):
    """DATCOM 列名规范化：'X-C.P.' -> 'XCP'，'CL/CD' -> 'CL_CD'。"""
    key = name.strip().upper()
    if key in COLUMN_ALIASES:
        return COLUMN_ALIASES[key]
    return re.sub(r"[^A-Za-z0-9]+", "_", key).strip("_")


def _looks_like_header(stripped):
    """判断一行是否是系数表表头（以 ALPHA 开头、其余为字母型列名）。"""
    tokens = stripped.split()
    if len(tokens) < 2 or tokens[0].upper() != "ALPHA":
        return None
    if not all(_HEADER_TOKEN.match(t) for t in tokens[1:]):
        return None
    return tokens


def _parse_number(token):
    return float(token) if _is_number(token) else float("nan")


def parse_datcom_output(text):
    """
    解析 DATCOM 输出，把每页表里的系数按 (MACH, ALPHA) 合并成一张表。

    输出里同一马赫数会分多页给出：静系数（CN/CM/CA/CY/CLN/CLL）、
    气动系数（CL/CD/CL-CD/X-C.P.）、静导数（CNA/CMA/...）、动导数（CNQ/...）；
    每页表头第一列都是 ALPHA，按列名合并即可得到完整的一行气动数据。

    Returns
    -------
    pandas.DataFrame
    """
    if not text or not text.strip():
        return pd.DataFrame()

    lines = text.splitlines()
    records = {}          # (mach, alpha) -> {列名: 值}
    current_mach = None
    i = 0
    while i < len(lines):
        line = lines[i]
        mach_match = _MACH_LINE.search(line)
        if mach_match:
            current_mach = float(mach_match.group(1))

        header = _looks_like_header(line.strip())
        if header is None:
            i += 1
            continue

        columns = [_norm_column(t) for t in header]
        n_cols = len(columns)
        alpha_col = columns.index("ALPHA") if "ALPHA" in columns else 0

        j = i + 1
        while j < len(lines):
            row = lines[j].strip()
            if not row:
                j += 1
                continue
            tokens = row.split()
            # 数据行：列数与表头一致，且首列是带小数点的数值。
            # （"PANEL DEFLECTION ANGLES" 那种 "1  0.00 ..." 行首列是整数，会被排除）
            if len(tokens) != n_cols or "." not in tokens[0] or not _is_number(tokens[0]):
                break
            values = [_parse_number(t) for t in tokens]
            alpha = values[alpha_col]
            if current_mach is None or math.isnan(alpha):
                j += 1
                continue
            key = (round(current_mach, 4), round(alpha, 4))
            record = records.setdefault(key, {})
            for name, value in zip(columns, values):
                record[name] = value
            j += 1
        i = max(j, i + 1)

    if not records:
        return pd.DataFrame()

    df = pd.DataFrame([
        {"MACH": mach, "ALPHA": alpha, **values}
        for (mach, alpha), values in records.items()
    ])
    df = df.sort_values(by=["MACH", "ALPHA"]).reset_index(drop=True)

    ordered = [c for c in PREFERRED_COLUMNS if c in df.columns]
    ordered += [c for c in df.columns if c not in ordered]
    return df[ordered]


# =============================================================================
# 6. 系数整理（内存里的每工况一行，只进 run.json，不落盘）
# =============================================================================

def build_output_table(df, meta):
    """
    把解析结果整理成"一行一个工况"的系数表（内存对象，不写文件）。

    列 = 来流输入（马赫数 / 攻角 / 高度）+ 11 个几何输入 + OUTPUT_COEFFICIENTS
    里的气动系数。输入参数一律用中文列名，便于直接对照 README 参数。
    **不记舵面翼型与鼻锥头型的参数**：它们属于 missile_spec.py 的固定配置，
    不进输入也不进系数（需要知道当时用的哪套截面，看运行时控制台打印）。
    这张表只用于第 8 步写 `run.json`；库里的 `datcom_task` 由 db.py 按工况回填。

    Returns
    -------
    pandas.DataFrame
    """
    geometry = meta["geometry_m"]
    altitude_m = meta["flow"]["altitude_m"]

    rows = []
    for _, row in df.iterrows():
        record = {
            FLOW_COLUMN_NAMES["mach"]: row.get("MACH"),
            FLOW_COLUMN_NAMES["alpha"]: row.get("ALPHA"),
            FLOW_COLUMN_NAMES["alt"]: altitude_m,
        }
        for key in REQUIRED_GEOMETRY_KEYS:
            record[GEOMETRY_CN_NAMES[key]] = geometry[key]
        for datcom_name, cn_name in OUTPUT_COEFFICIENTS:
            record[cn_name] = row.get(datcom_name, float("nan"))
        rows.append(record)

    columns = [FLOW_COLUMN_NAMES[key] for key in ("mach", "alpha", "alt")]
    columns += [GEOMETRY_CN_NAMES[key] for key in REQUIRED_GEOMETRY_KEYS]
    columns += [cn_name for _datcom_name, cn_name in OUTPUT_COEFFICIENTS]
    return pd.DataFrame(rows, columns=columns)


def _flow_matches(row, mach, alpha):
    """DATCOM 解析值与库内/输入表的来流浮点按四位小数对齐。"""
    try:
        got_mach = float(row[FLOW_COLUMN_NAMES["mach"]])
        got_alpha = float(row[FLOW_COLUMN_NAMES["alpha"]])
    except (TypeError, ValueError):
        return False
    return abs(got_mach - mach) <= 5e-4 and abs(got_alpha - alpha) <= 5e-4


def attach_case_identity(table, case):
    """给系数表加上能回到工况清单的三列。演示算例没有工况清单时原样返回。"""
    conditions = case.get("conditions")
    if not conditions or table.empty:
        return table
    geometry_ids = []
    condition_ids = []
    altitude_texts = []
    for _, row in table.iterrows():
        match = next((item for item in conditions if _flow_matches(row, item["mach"], item["alpha"])), None)
        geometry_ids.append(case["name"] if match else "")
        condition_ids.append(match["condition_id"] if match else "")
        altitude_texts.append(match["altitude_text"] if match else "")
    tagged = table.copy()
    tagged.insert(0, "altitude_m", altitude_texts)
    tagged.insert(0, "condition_id", condition_ids)
    tagged.insert(0, "geometry_id", geometry_ids)
    return tagged


# =============================================================================
# 7. 单算例执行
# =============================================================================

def clear_dir(path):
    """清空目录内容（保留目录本身）。"""
    if os.path.exists(path):
        for item in os.listdir(path):
            target = os.path.join(path, item)
            if os.path.isdir(target):
                shutil.rmtree(target, ignore_errors=True)
            else:
                os.remove(target)
    else:
        os.makedirs(path, exist_ok=True)


def _utc_stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _utc_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_run_id(geometry_id, stamp=None):
    """`<geometry_id>__shared__<时间戳>`：一次 DATCOM 批次覆盖多个工况，中段写 shared。"""
    return RUN_ID_SEPARATOR.join((geometry_id, SHARED_CONDITION_ID, stamp or _utc_stamp()))


def _workspace_rel(path):
    return os.path.relpath(os.path.abspath(path), WORKSPACE_ROOT).replace("\\", "/")


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_records(paths):
    records = []
    for path in paths:
        if not path or not os.path.isfile(path):
            continue
        records.append({
            "path": _workspace_rel(path),
            "size": os.path.getsize(path),
            "sha256": _sha256(path),
        })
    return records


def _float_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def write_run_manifest(out_dir, run_id, payload):
    """把本批运行记录写到 `<结果根>/<geometry_id>/<run_id>/run.json`。"""
    manifest_dir = os.path.join(out_dir, run_id)
    os.makedirs(manifest_dir, exist_ok=True)
    path = os.path.join(manifest_dir, RUN_MANIFEST_NAME)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return path


def run_one_case(case, work_dir, run_id=None):
    """
    渲染一个算例输入 → 在 work_dir 运行 datcom → 收集产物并解析。

    翼型与头型按算例（= 输入表里该 geometry_id 的那几行）取，不再读配置区。

    Returns
    -------
    dict
        含 name / n_records / conditions / out_dir / run_id / manifest_path 等信息；
        失败时抛出异常。
    """
    name = case["name"]
    geometry = case["geometry"]
    mach_list = case["mach"]
    alpha_list = case["alpha"]
    altitude_m = case["alt"]
    run_id = run_id or make_run_id(name)
    started_at = _utc_iso()

    # 1) 生成 for005 文本（11 个主尺寸 + 来流条件 → DATCOM 卡片）
    #    翼型与头型来自算例（输入表每一行），缺列时才回落到 missile_spec.py 的默认值。
    for005_text, meta = build_for005(
        geometry, mach_list, alpha_list, altitude_m,
        xcg_m=case.get("xcg", XCG_M),
        le_mode=case.get("le_mode", LE_MODE),
        fin_phase=case.get("fin_phase", FIN_PHASE),
        cruciform_count=case.get("cruciform_count", CRUCIFORM_COUNT),
        section=case.get("section"),
        nose=case.get("nose"),
    )

    # 2) 几何核对产物先落盘：即使后面 DATCOM 跑失败，也能据此确认几何建对没有
    out_dir = os.path.join(RESULT_ROOT, name)
    os.makedirs(out_dir, exist_ok=True)
    print_geometry_brief(meta)
    geom_txt, geom_png, checks = write_geometry_outputs(
        out_dir, name, meta, for005_text, baseline=BASELINE_GEOMETRY)
    bad = [msg for ok, msg in checks if not ok]
    print(f"    几何自检: {len(checks) - len(bad)}/{len(checks)} 项通过 → "
          f"{os.path.basename(geom_txt)}" + (f" + {os.path.basename(geom_png)}" if geom_png else ""))
    for msg in bad:
        print(f"    [NG] {msg}")

    # 3) 落盘并运行（工作目录先清空，保证每次从干净状态开始）
    clear_dir(work_dir)
    for005_path = os.path.join(work_dir, FOR005_NAME)
    with open(for005_path, "w", encoding="utf-8") as f:
        f.write(for005_text)
    write_input_redirect(work_dir, input_name=FOR005_NAME)
    completed, stdout_text, stderr_text = run_datcom(
        DATCOM_EXE, work_dir, case.get("timeout", TIMEOUT_SECONDS))
    log_path = os.path.join(out_dir, archived_filename(name, DATCOM_LOG_NAME))
    with open(log_path, "w", encoding="utf-8") as log_file:
        log_file.write(stdout_text)
        if stderr_text:
            if stdout_text and not stdout_text.endswith("\n"):
                log_file.write("\n")
            log_file.write(stderr_text)

    # 4) 读取原始结果
    result_path, result_text = read_result_file(work_dir)
    if result_text is None:
        raise RuntimeError(
            f"算例 '{name}' 未生成结果文件 {FOR006_NAME}，"
            f"请检查工作目录 {work_dir} 中的 for005.dat"
        )

    # 4.1) DATCOM 原生几何外形（Tecplot ASCII）：拷进算例目录，并反过来核对建模
    tecplot_path = None
    tecplot_src = os.path.join(work_dir, FOR022_NAME)
    if os.path.exists(tecplot_src):
        tecplot_path = os.path.join(out_dir, archived_filename(name, FOR022_NAME))
        shutil.copyfile(tecplot_src, tecplot_path)
        try:
            with open(tecplot_src, "r", encoding="utf-8", errors="replace") as f:
                zones = parse_tecplot_geometry(f.read())
        except OSError as exc:
            print(f"[WARN] 算例 '{name}': 读取 {FOR022_NAME} 失败（{exc}）")
            zones = []
        geo_checks, geo_rows = check_tecplot_geometry(meta, zones)
        print(f"    {append_tecplot_geometry_check(geom_txt, geo_checks, geo_rows)}"
              f" → {os.path.basename(tecplot_path)}（可拖进 Tecplot 360）")
        for ok, msg in geo_checks:
            if not ok:
                print(f"    [NG] {msg}")
    else:
        print(f"[WARN] 算例 '{name}': DATCOM 没有写出 {FOR022_NAME}（Tecplot 几何外形）")

    # 5) 解析
    df = parse_datcom_output(result_text)
    expected = len(mach_list) * len(alpha_list)
    if df.empty:
        hints = extract_error_hints(result_text)
        if hints:
            print(f"[WARN] 算例 '{name}' 解析到 0 条记录。DATCOM 输出中的错误/警告线索:")
            for h in hints:
                print(f"       > {h}")
        else:
            print(f"[WARN] 算例 '{name}' 解析到 0 条记录，且输出中未见明显错误行，"
                  f"请人工检查 {work_dir} 目录中的原始输出格式。")
    elif len(df) < expected:
        print(f"[WARN] 算例 '{name}': 预期 {expected} 个工况，实际解析到 {len(df)} 行。")

    # 6) 拷贝原始产物。算例目录用带几何标识的归档名，.work 里仍是协议原名。
    archived_input = archived_filename(name, FOR005_NAME)
    archived_raw = archived_filename(name, os.path.basename(result_path))
    shutil.copyfile(for005_path, os.path.join(out_dir, archived_input))
    shutil.copyfile(result_path, os.path.join(out_dir, archived_raw))

    # 6.1) 系数：只在内存里整理成"每工况一行"，供第 8 步写进 run.json。
    #      **不写 CSV**——这些系数由 db.py record-review 按工况写进 `datcom_task`，
    #      再单独存一份表只会和库里的值漂移。
    table = None
    if not df.empty:
        table = attach_case_identity(build_output_table(df, meta), case)
        missing = [cn for datcom_name, cn in OUTPUT_COEFFICIENTS
                   if datcom_name not in df.columns]
        if missing:
            print(f"[WARN] 算例 '{name}': DATCOM 输出里没有这些系数，运行记录对应项留空: "
                  + "、".join(missing))
        status = append_coefficient_check(geom_txt, df)
        if status:
            print(f"    {status}")

    # 7) 参数快照：以后想复现某个算例，看这个文件即可
    params = {
        "case": name,
        "script": os.path.basename(__file__),
        "created": datetime.now().isoformat(timespec="seconds"),
        "mass_unit": "m",
        "datcom_input_unit": "in",
        **meta,
    }
    with open(os.path.join(out_dir, archived_filename(name, PARAMS_NAME)), "w", encoding="utf-8") as f:
        json.dump(params, f, ensure_ascii=False, indent=2)

    # 8) 本批运行记录：run_id、每工况的系数、几何自检结论、进程退出码与产物指纹。
    #    数据库那边按它回填 datcom_task，审核按它逐条比对。
    condition_records = []
    if not df.empty:
        for record in table.to_dict("records"):
            coefficients = {
                datcom_name: _float_or_none(record.get(cn_name))
                for datcom_name, cn_name in OUTPUT_COEFFICIENTS
            }
            condition_records.append({
                "condition_id": str(record.get("condition_id") or ""),
                "mach": _float_or_none(record.get(FLOW_COLUMN_NAMES["mach"])),
                "alpha_deg": _float_or_none(record.get(FLOW_COLUMN_NAMES["alpha"])),
                "altitude_m": _float_or_none(record.get(FLOW_COLUMN_NAMES["alt"])),
                **coefficients,
            })
    manifest = {
        "schemaVersion": 1,
        "runId": run_id,
        "stage": "datcom",
        "status": "PASSED" if (len(df) == expected and not bad) else "FAILED",
        "geometry_id": name,
        "altitude_m": altitude_m,
        "startedAt": started_at,
        "finishedAt": _utc_iso(),
        "datcom": {
            "executable": os.path.basename(DATCOM_EXE),
            "returncode": getattr(completed, "returncode", None),
            "expectedConditions": expected,
            "parsedConditions": len(df),
        },
        "shape": {
            "fin_section": meta["derived"]["fin_section"],
            "nose_shape": meta["derived"]["nose_shape"],
        },
        "geometryChecks": {"total": len(checks), "failed": len(bad), "messages": bad},
        "conditions": condition_records,
        "artifacts": _artifact_records([
            os.path.join(out_dir, archived_input),
            os.path.join(out_dir, archived_raw),
            geom_txt,
            geom_png,
            log_path,
            tecplot_path,
            os.path.join(out_dir, archived_filename(name, PARAMS_NAME)),
        ]),
        "error": None,
    }
    manifest_path = write_run_manifest(out_dir, run_id, manifest)
    print(f"    运行记录: {_workspace_rel(manifest_path)}（{len(condition_records)} 个工况）")

    return {
        "name": name,
        "n_records": len(df),
        "expected": expected,
        "out_dir": out_dir,
        "run_id": run_id,
        "manifest_path": manifest_path,
        "status": manifest["status"],
        "conditions": condition_records,
        "geometry_txt": geom_txt,
        "geometry_png": geom_png,
        "geometry_tecplot": tecplot_path,
        "checks_failed": len(bad),
        "raw_result": os.path.basename(result_path),
    }


# =============================================================================
# 8. 命令行与主流程
# =============================================================================

def _parse_table_float(text, where, column):
    """把一行的单元格解析成有限浮点数。空单元格直接报错，不用演示默认值填上。

    `where` 是这一行的出处（"输入表第 2 行" / "库内低保真任务第 2 行"），只用于报错。
    """
    raw = (text or "").strip()
    if raw == "":
        raise ValueError(f"{where}的 {column} 是空的。")
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{where}的 {column} 不是数字：{raw}") from exc
    if not math.isfinite(value):
        raise ValueError(f"{where}的 {column} 不是有限数字：{raw}")
    return value


def _reject_run_id_separator(value, where, column):
    """run_id 从右侧两处 __ 拆开，标识本身不能再含有 __。"""
    if "__" in value:
        raise ValueError(
            f"{where}的 {column} 含有 __，"
            f"无法从 run_id 右侧拆开：{value!r}"
        )


def _case_name_from_geometry_id(geometry_id, where):
    """算例目录名使用 geometry_id。拒绝路径分隔符，避免写出结果根目录之外。"""
    name = geometry_id.strip()
    if not name or name in {".", ".."} or any(sep in name for sep in ("/", "\\", ":")):
        raise ValueError(f"{where}的 geometry_id 不能作为目录名：{geometry_id!r}")
    _reject_run_id_separator(name, where, "geometry_id")
    return name


def _shape_from_row(row, where):
    """读一行里的翼型与头型；缺列或空单元格回落到 `missile_spec.py` 的默认值。

    返回 `(section, nose, identity)`。`identity` 用来检查"同一个 geometry_id 的各行
    翼型/头型必须一致"——翼型是几何身份的一部分，同一几何不可能有两种舵面截面。
    """
    raw_kind = (row.get("fin_section_type") or "").strip().lower()
    aliases = {"hex": "HEX", "hexagon": "HEX", "naca": "NACA"}
    if raw_kind and raw_kind not in aliases:
        raise ValueError(
            f"{where}的 fin_section_type = {raw_kind!r} 不合法，"
            "只能是 hex / naca。")
    kind = aliases.get(raw_kind)          # None = 用配置区的默认种类

    def number(name):
        text = (row.get(name) or "").strip()
        if text == "":
            return None
        try:
            return float(text)
        except ValueError as exc:
            raise ValueError(f"{where}的 {name} 不是数字：{text}") from exc

    def integer(name):
        value = number(name)
        if value is None:
            return None
        if abs(value - round(value)) > 1e-9:
            raise ValueError(f"{where}的 {name} 必须是整数，收到 {value}。")
        return int(round(value))

    effective_kind = kind or _section_params(FIN_SECTION)[0].upper()
    if effective_kind == "NACA":
        section = make_fin_section(
            "NACA",
            thickness_percent=number("thickness_percent"),
            le_radius_index=integer("le_radius_index"),
            max_thickness_tenths=integer("max_thickness_tenths"),
        )
    else:
        section = make_fin_section(
            "HEX",
            thickness_percent=number("thickness_percent"),
            flat_percent=number("flat_percent"),
            le_radius=number("le_radius"),
        )
    nose_text = (row.get("nose_shape") or "").strip().lower()
    nose = resolve_nose_shape(nose_text or None)
    identity = (effective_kind, section.describe(), nose.key)
    return section, nose, identity


def _read_master_rows(path):
    """读外部输入表（`--input` 入口），返回行列表；缺可选列时给出提示。"""
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"找不到输入表：{path}\n"
            "不给 --input 时默认读库；要用外部表请确认路径（相对路径以工作区根为准）。"
        )

    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        missing = [column for column in MASTER_TABLE_COLUMNS if column not in header]
        if missing:
            raise ValueError(
                "输入表缺少列：" + ", ".join(missing)
                + "。需要的必填列是：" + ",".join(MASTER_TABLE_COLUMNS)
                + "；可选的翼型/头型列：" + ",".join(SHAPE_COLUMNS)
            )
        absent = [column for column in SHAPE_COLUMNS if column not in header]
        if absent:
            print("[INFO] 输入表没有这些列，按 missile_spec.py 的默认值处理："
                  + ", ".join(absent))
        return list(reader)


def load_cases_from_master_table(path):
    """从外部输入表生成算例（`--input` 入口）。"""
    return _build_cases_from_rows(_read_master_rows(path), "输入表")


# -----------------------------------------------------------------------------
# 数据库取数（默认入口）：只 SELECT，读到内存后立刻关连接，DATCOM 那几秒不占库。
# -----------------------------------------------------------------------------
def _load_db_module():
    """懒导入 `scripts/db.py`：只有读库才需要它，`--demo` / `--input` 不加载。

    复用它的库路径解析、`SCHEMA_VERSION` 与连接参数（PRAGMA），本脚本不写库。
    """
    if DB_SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, DB_SCRIPTS_DIR)
    import db  # noqa: PLC0415 —— 放在函数内，避免给 --demo / --input 引入库依赖

    return db


def database_path(cli_value=None):
    """库文件路径（解析顺序见 `scripts/db.py`）：读库与打印共用这一处。"""
    return _load_db_module().resolve_database(cli_value)


def _read_database_rows(database=None, geometry_id=None, altitude=None,
                        condition_ids=None):
    """从 `datcom_task ⋈ geometry ⋈ condition` 读出行，列名与输入表一致。

    三个过滤条件都为 None 时取库里全部低保真任务。库内取出的值统一转成字符串、
    `NULL` 转空串，好让 `_build_cases_from_rows` 复用同一套按文本写的校验。
    """
    db = _load_db_module()
    db_path = database_path(database)
    if not db_path.exists():
        raise FileNotFoundError(f"找不到数据库：{db_path}\n先运行：python scripts\\db.py init")

    columns = [
        "t.geometry_id AS geometry_id",
        "t.condition_id AS condition_id",
        *(f"g.{key} AS {key}" for key in REQUIRED_GEOMETRY_KEYS),
        *(f"g.{key} AS {key}" for key in SHAPE_COLUMNS),
        "c.mach AS Ma",
        "c.alpha_deg AS alpha_deg",
        "c.altitude_m AS altitude_m",
    ]
    conditions = []
    params: list[object] = []
    if geometry_id:
        conditions.append("t.geometry_id = ?")
        params.append(geometry_id)
    if altitude is not None:
        conditions.append("ABS(c.altitude_m - ?) < 1e-9")
        params.append(float(altitude))
    if condition_ids:
        conditions.append(
            "t.condition_id IN (" + ", ".join("?" for _ in condition_ids) + ")")
        params.extend(condition_ids)
    statement = (
        "SELECT " + ", ".join(columns)
        + " FROM datcom_task t"
        " JOIN geometry g ON g.geometry_id = t.geometry_id"
        " JOIN condition c ON c.condition_id = t.condition_id"
        + (" WHERE " + " AND ".join(conditions) if conditions else "")
        + " ORDER BY t.geometry_id, c.altitude_m, c.mach, c.alpha_deg"
    )

    conn = db.connect(db_path)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        version = row[0] if row else None
        if version != db.SCHEMA_VERSION:
            raise ValueError(
                f"库内 schema_version={version!r} 与本工作区的 {db.SCHEMA_VERSION!r} 不一致；"
                "先运行 python scripts\\db.py init 完成迁移再取数。")
        rows = conn.execute(statement, params).fetchall()
    finally:
        conn.close()

    if not rows:
        raise ValueError(
            f"库里没有取到低保真任务：{db_path}"
            "（--geometry-id / --altitude / --condition-id 过滤后为空；"
            "先确认数据已导入：python scripts\\db.py import --table low）")
    # 与 CSV 行同构：值一律成字符串，NULL 视为空单元格。
    return [{key: ("" if value is None else str(value)) for key, value in dict(item).items()}
            for item in rows]


def load_cases_from_database(database=None, geometry_id=None, altitude=None,
                             condition_ids=None):
    """从库里直接生成算例（默认入口）：不落 CSV、不经过任何中间文件。

    三个过滤条件任一为 None 表示该维度不过滤。派发器给 `condition_ids`，保证只算
    它刚领走的那几条，不会把同组的其他行一起算掉。
    """
    return _build_cases_from_rows(
        _read_database_rows(database, geometry_id, altitude, condition_ids),
        "库内低保真任务")


def _build_cases_from_rows(raw_rows, source):
    """把「一行一个工况」的表校验、分组、拼成算例；库与外部表两条入口共用这一份。

    同一个 geometry_id 的 11 个几何尺寸必须一致。同一个 geometry_id 加同一个
    altitude_m 合成一次调用。这一组里的马赫数与攻角必须刚好构成完整的矩形组合，
    因为一次 DATCOM 调用会计算这两个列表的全部搭配。
    `source` 拼进报错文字，指明这一行来自哪里（"输入表第 2 行" / "库内低保真任务第 2 行"）。
    """
    if not raw_rows:
        raise ValueError(f"{source}没有数据行。")

    grouped = {}
    order = []
    seen_triples = set()
    for index, row in enumerate(raw_rows, start=2):
        where = f"{source}第 {index} 行"
        geometry_id = _case_name_from_geometry_id(row.get("geometry_id", ""), where)
        condition_id = (row.get("condition_id") or "").strip()
        if not condition_id:
            raise ValueError(f"{where}的 condition_id 是空的。")
        _reject_run_id_separator(condition_id, where, "condition_id")
        altitude_text = (row.get("altitude_m") or "").strip()
        _reject_run_id_separator(altitude_text, where, "altitude_m")
        altitude_m = _parse_table_float(altitude_text, where, "altitude_m")
        if altitude_m < 0:
            raise ValueError(f"{where}的 altitude_m 不能为负。")
        geometry = {
            key: _parse_table_float(row.get(key), where, key)
            for key in REQUIRED_GEOMETRY_KEYS
        }
        section, nose, shape_identity = _shape_from_row(row, where)
        mach = _parse_table_float(row.get("Ma"), where, "Ma")
        alpha = _parse_table_float(row.get("alpha_deg"), where, "alpha_deg")
        if mach <= 0:
            raise ValueError(f"{where}的 Ma 必须大于 0。")
        if abs(alpha) >= 90:
            raise ValueError(f"{where}的 alpha_deg 绝对值必须小于 90。")
        triple = (geometry_id, condition_id, altitude_text)
        if triple in seen_triples:
            raise ValueError(
                f"{where}与已有行重复："
                f"{geometry_id}，{condition_id}，altitude_m={altitude_text}。"
            )
        seen_triples.add(triple)

        bucket = grouped.get(geometry_id)
        if bucket is None:
            bucket = {"geometry": geometry, "row": where, "altitudes": {},
                      "section": section, "nose": nose, "shape": shape_identity}
            grouped[geometry_id] = bucket
            order.append(geometry_id)
        elif any(abs(bucket["geometry"][key] - geometry[key]) > 1e-9 for key in REQUIRED_GEOMETRY_KEYS):
            raise ValueError(
                f"geometry_id {geometry_id} 在 {bucket['row']} 和 {where} 的几何尺寸不一致。"
            )
        elif bucket["shape"] != shape_identity:
            raise ValueError(
                f"geometry_id {geometry_id} 在 {bucket['row']} 和 {where} 的翼型/头型不一致："
                f"{bucket['shape']} vs {shape_identity}。翼型是几何身份的一部分，"
                "同一个 geometry_id 只能有一种舵面截面与一种头型。"
            )
        altitude_bucket = bucket["altitudes"].get(altitude_text)
        if altitude_bucket is None:
            altitude_bucket = {"alt": altitude_m, "conditions": [], "row": where}
            bucket["altitudes"][altitude_text] = altitude_bucket
        elif abs(altitude_bucket["alt"] - altitude_m) > 1e-9:
            raise ValueError(
                f"geometry_id {geometry_id} 的 altitude_m 单元格 {altitude_text!r} "
                f"不能同时对应两个数值。"
            )
        for old in altitude_bucket["conditions"]:
            if old["condition_id"] == condition_id:
                raise ValueError(
                    f"geometry_id {geometry_id}、altitude_m={altitude_text} "
                    f"的 condition_id {condition_id} 重复。"
                )
            if abs(old["mach"] - mach) <= 1e-9 and abs(old["alpha"] - alpha) <= 1e-9:
                raise ValueError(
                    f"{where}与 {old['row']} 的马赫数和攻角重复："
                    f"{geometry_id}，altitude_m={altitude_text}。"
                )
        altitude_bucket["conditions"].append({
            "condition_id": condition_id,
            "mach": mach,
            "alpha": alpha,
            "altitude_text": altitude_text,
            "row": where,
            "run_id": f"{geometry_id}__{condition_id}__{altitude_text}",
        })
        altitude_bucket["conditions"].append({
            "condition_id": condition_id,
            "mach": mach,
            "alpha": alpha,
            "altitude_text": altitude_text,
            "row": index,
            "run_id": f"{geometry_id}__{condition_id}__{altitude_text}",
        })

    cases = []
    for geometry_id in order:
        bucket = grouped[geometry_id]
        normalized, notes = normalize_geometry(bucket["geometry"])
        for note in notes:
            print(f"[INFO] 算例 '{geometry_id}': {note}")
        for altitude_text, altitude_bucket in bucket["altitudes"].items():
            conditions = altitude_bucket["conditions"]
            mach_list = sorted({item["mach"] for item in conditions})
            alpha_list = sorted({item["alpha"] for item in conditions})
            present = {(item["mach"], item["alpha"]) for item in conditions}
            expected = {(mach, alpha) for mach in mach_list for alpha in alpha_list}
            if present != expected:
                missing_pairs = ", ".join(
                    f"(Ma={mach:g}, alpha={alpha:g})" for mach, alpha in sorted(expected - present)
                )
                raise ValueError(
                    f"geometry_id {geometry_id}、altitude_m={altitude_text} 的来流不是完整组合，"
                    f"一次 DATCOM 调用仍会算完全部搭配。本批还缺：{missing_pairs}。"
                )
            cases.append({
                "name": geometry_id,
                "geometry": normalized,
                "mach": mach_list,
                "alpha": alpha_list,
                "alt": altitude_bucket["alt"],
                "altitude_text": altitude_text,
                "conditions": conditions,
                "section": bucket["section"],
                "nose": bucket["nose"],
            })
    return cases


def input_mode(args):
    """数据来源：`demo` / `table`（`--input`）/ `database`（默认）。"""
    if args.demo:
        return "demo"
    if args.input:
        return "table"
    return "database"


def build_cases(args):
    """
    构造算例列表。每一项是一个 dict，键的含义就是全脚本对「算例」的定义：

        name              算例名 = 结果目录名（就是 geometry_id）
        geometry          11 个主尺寸（m），已过 normalize_geometry
        mach/alpha/alt    来流：马赫数列表、攻角列表（度）、高度（m）
        altitude_text     高度原值（打印用，可能是字符串）
        conditions        这一格的全部 (mach, alpha) 行，合并时按它对齐
        le_mode / fin_phase / cruciform_count / xcg / timeout
                          可选覆盖，缺项走 missile_spec.py 的默认值
        section / nose    这一几何的舵面截面与头型对象，取自库或输入表的
                          fin_section_type 等列（缺列时是 missile_spec.py 的默认值）

    默认从库里取行；`--input <csv>` 改读外部表。`--demo` 的整套演示算例在
    scripts/demo_cases.py，这里懒导入，下面两条路径都不会加载它。
    """
    if args.demo:
        import demo_cases

        return demo_cases.build(args)

    demo_switches = []
    if args.params:
        demo_switches.append("--params")
    if args.mach:
        demo_switches.append("--mach")
    if args.alpha:
        demo_switches.append("--alpha")
    if args.alt is not None:
        demo_switches.append("--alt")
    if args.name:
        demo_switches.append("--name")
    if demo_switches:
        raise ValueError(
            "、".join(demo_switches) + " 只在 --demo 下有效。"
            "正式运行默认从库里取几何与来流；要用外部输入表请加 --input <csv>。"
        )

    if args.from_db and args.input:
        raise ValueError("--from-db 与 --input 互斥：要么读库，要么读外部输入表。")

    if input_mode(args) == "database":
        cases = load_cases_from_database(args.database, args.geometry_id,
                                         args.altitude, args.condition_id)
    else:
        db_switches = [name for name, given in (
            ("--from-db", args.from_db),
            ("--geometry-id", args.geometry_id is not None),
            ("--altitude", args.altitude is not None),
            ("--condition-id", args.condition_id is not None),
            ("--database", args.database is not None),
        ) if given]
        if db_switches:
            raise ValueError("、".join(db_switches) + " 只在读库时有效（不要与 --input 同时给）。")
        input_path = args.input
        if not os.path.isabs(input_path):
            input_path = os.path.join(WORKSPACE_ROOT, input_path)
        cases = load_cases_from_master_table(input_path)

    if args.run_id and len(cases) > 1:
        raise ValueError("--run-id 只能用于单个算例；多算例请让脚本自己生成 run_id。")
    for case in cases:
        case.setdefault("timeout", args.timeout)
    return cases


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="按 README 的几何参数与来流条件批量调用 Missile DATCOM 求气动参数。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="数据来源：默认直接读库（datcom_task ⋈ geometry ⋈ condition，只读，不落中间表）；"
               "--input <csv> 改读外部输入表；--demo 用 demo_cases.py 的演示参数。\n"
               "结果写入 data_lib/runs/low/<geometry_id>/："
               "<geometry_id>_for005.dat、<geometry_id>_for006.dat、<geometry_id>_for022.dat、"
               "<geometry_id>_geometry_check.txt、<geometry_id>_geometry_check.png、"
               "<geometry_id>_case_params.json、<geometry_id>_datcom.log，"
               "以及 <run_id>/run.json（本批每个工况的系数都在这份运行记录里）。"
               "不再另写 aero_coefficients.csv：系数由 db.py record-review 按工况写进 "
               "datcom_task。datcom.exe 运行时使用 data_lib/runs/low/.work 里的 for005.dat。",
    )
    parser.add_argument("--demo", action="store_true",
                        help="使用 scripts/demo_cases.py 里的演示几何、来流和算例，不读库也不读表。"
                             "--params、--mach、--alpha、--alt、--name 只在此模式下有效。")
    parser.add_argument("--params", nargs="+", metavar="JSON",
                        help="仅 --demo：几何参数 JSON（11 个主尺寸，单位 m），每个文件一个算例。")
    parser.add_argument("--name", help="仅 --demo：算例名，只能和单个 --params 文件一起使用。")
    parser.add_argument("--mach", nargs="+", type=float,
                        help="仅 --demo：覆盖马赫数列表（默认见 demo_cases.DEMO_MACH）。")
    parser.add_argument("--alpha", nargs="+", type=float,
                        help="仅 --demo：覆盖攻角列表（度，默认见 demo_cases.DEMO_ALPHA）。")
    parser.add_argument("--alt", type=float,
                        help="仅 --demo：覆盖飞行高度（m，默认见 demo_cases.DEMO_ALTITUDE）。")
    parser.add_argument("--from-db", action="store_true",
                        help="从库里取几何与来流（不给 --input 时就是默认来源，加这个开关只为明示）。")
    parser.add_argument("--geometry-id", metavar="ID",
                        help="只算这个 geometry_id；默认算库里全部低保真任务。")
    parser.add_argument("--altitude", type=float, metavar="M",
                        help="只算这个飞行高度（m）；默认算该几何的全部高度。")
    parser.add_argument("--condition-id", nargs="+", metavar="ID",
                        help="只算这几个工况（派发器用，保证与它刚领走的行一致）。")
    parser.add_argument("--database", metavar="DB",
                        help="库文件路径（默认取 workspace.json 的 database，"
                             "可用环境变量 MISSILE_DB 覆盖；相对路径以工作区根为准）。")
    parser.add_argument("--input", default=None, metavar="CSV",
                        help="改读外部输入表（不给则读库；相对路径以工作区根为准）。"
                             "表头同 db.py export --format cases-csv 的导出，"
                             "可多带翼型/头型列，缺列时回落 missile_spec.py 的默认值。")
    parser.add_argument("--run-id", default=None,
                        help="本次批次的 run_id（默认 <geometry_id>__shared__<时间戳>）；"
                             "只在单个算例时允许指定。")
    parser.add_argument("--dry-run", action="store_true",
                        help="只生成输入卡片到 data_lib/runs/low/<算例名>/，不调用 datcom。")
    parser.add_argument("--list", action="store_true", help="列出算例与工况组合后退出。")
    parser.add_argument("--timeout", type=float, default=TIMEOUT_SECONDS,
                        help=f"单算例超时秒数（默认 {TIMEOUT_SECONDS}）。")
    return parser.parse_args(argv)


def describe_cases(cases):
    """打印算例清单与工况数量，便于运行前核对。"""
    for case in cases:
        mach = case["mach"]
        alpha = case["alpha"]
        print(f"  算例 {case['name']}: "
              f"{len(mach)} 个马赫 × {len(alpha)} 个攻角 = {len(mach) * len(alpha)} 个工况")
        print(f"    马赫数: {', '.join(f'{m:g}' for m in mach)}")
        print(f"    攻角  : {', '.join(f'{a:g}' for a in alpha)} 度")
        alt_label = case.get("altitude_text")
        if alt_label is None:
            alt_label = f"{case['alt']:g}"
        print(f"    高度  : {alt_label} m")
        geometry = case["geometry"]
        print("    几何  : " + ", ".join(f"{k}={v:g}" for k, v in geometry.items()))
        nose = case.get("nose") or resolve_nose_shape()
        section = case.get("section") or FIN_SECTION
        print(f"    头型  : {nose.label()}（来自库或输入表的 {nose.key} 列，缺列时用配置区默认值）")
        print(f"    翼型  : {section.describe()}")


def main(argv=None):
    """批量执行算例，结果集中保存到 RESULT_ROOT。"""
    args = parse_args(argv)

    if not os.path.exists(DATCOM_EXE):
        print(f"[ERROR] 找不到 DATCOM 可执行文件: {DATCOM_EXE}")
        return 1

    try:
        cases = build_cases(args)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"[ERROR] 算例配置有误:\n{exc}")
        return 1

    if not cases:
        print("[WARN] 没有可运行的算例。")
        return 1

    print(f"[INFO] 项目根目录 : {PROJECT_ROOT}")
    mode = input_mode(args)
    if mode == "demo":
        print("[INFO] 数据来源   : 演示参数（--demo），未读取数据库与输入表")
    elif mode == "table":
        input_path = args.input
        if not os.path.isabs(input_path):
            input_path = os.path.join(WORKSPACE_ROOT, input_path)
        print(f"[INFO] 输入表     : {input_path}")
    else:
        print(f"[INFO] 数据来源   : 数据库 {database_path(args.database)}"
              "（datcom_task ⋈ geometry ⋈ condition，只读）")
    print(f"[INFO] DATCOM     : {DATCOM_EXE}")
    print(f"[INFO] 结果根目录 : {RESULT_ROOT}")
    print(f"[INFO] 待运行算例 : {len(cases)} 个")
    describe_cases(cases)
    print("=" * 70)

    if args.list:
        return 0

    os.makedirs(RESULT_ROOT, exist_ok=True)
    # 每个算例共用的临时工作目录（运行中间文件都在这，结束后删除）
    work_dir = os.path.join(RESULT_ROOT, WORK_SUBDIR)
    clear_dir(work_dir)

    if args.dry_run:
        for case in cases:
            text, meta = build_for005(
                case["geometry"], case["mach"], case["alpha"], case["alt"],
                xcg_m=case.get("xcg", XCG_M),
                le_mode=case.get("le_mode", LE_MODE),
                fin_phase=case.get("fin_phase", FIN_PHASE),
                cruciform_count=case.get("cruciform_count", CRUCIFORM_COUNT),
            )
            out_dir = os.path.join(RESULT_ROOT, case["name"])
            os.makedirs(out_dir, exist_ok=True)
            archived_input = archived_filename(case["name"], FOR005_NAME)
            with open(os.path.join(out_dir, archived_input), "w", encoding="utf-8") as f:
                f.write(text)
            print_geometry_brief(meta)
            geom_txt, geom_png, checks = write_geometry_outputs(
                out_dir, case["name"], meta, text, baseline=BASELINE_GEOMETRY)
            bad = [msg for ok, msg in checks if not ok]
            print(f"    几何自检: {len(checks) - len(bad)}/{len(checks)} 项通过")
            for msg in bad:
                print(f"    [NG] {msg}")
            print(f"[DRY-RUN] 已生成 {os.path.join(out_dir, archived_input)}"
                  f" + {os.path.basename(geom_txt)}"
                  + (f" + {os.path.basename(geom_png)}" if geom_png else ""))
        return 0

    summary = []
    for idx, case in enumerate(cases, 1):
        name = case["name"]
        print(f"\n{'─' * 70}")
        print(f"[{idx}/{len(cases)}] 算例: {name}")
        print(f"{'─' * 70}")
        run_id = args.run_id or make_run_id(name)
        try:
            info = run_one_case(case, work_dir, run_id=run_id)
            print(f"[OK] {name}: {info['n_records']} 条气动系数记录 → {info['out_dir']}")
            summary.append((name, info["n_records"], info["expected"],
                            info["raw_result"], run_id))
        except Exception as exc:  # noqa: BLE001 —— 单算例失败不中断批量
            print(f"[ERROR] 算例 '{name}' 运行失败: {exc}")
            # 失败也要留一份运行记录：派发器与审核都靠它定位原因
            try:
                write_run_manifest(os.path.join(RESULT_ROOT, name), run_id, {
                    "schemaVersion": 1,
                    "runId": run_id,
                    "stage": "datcom",
                    "status": "FAILED",
                    "geometry_id": name,
                    "altitude_m": case["alt"],
                    "finishedAt": _utc_iso(),
                    "conditions": [],
                    "artifacts": [],
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                })
            except OSError as write_exc:
                print(f"[WARN] 写失败运行记录失败: {write_exc}")
            summary.append((name, None, len(case["mach"]) * len(case["alpha"]),
                            "FAILED", run_id))

    # 清理临时工作目录
    shutil.rmtree(work_dir, ignore_errors=True)

    print("\n" + "=" * 70)
    print("批量运行汇总:")
    print("=" * 70)
    failed = 0
    for name, n_records, expected, raw, run_id in summary:
        if n_records is None:
            failed += 1
            print(f"  [FAIL] {name:<24s} {'-':>6s} 条  运行记录: {run_id}/run.json")
            continue
        ok = n_records == expected
        failed += 0 if ok else 1
        state = "OK  " if ok else "WARN"
        print(f"  [{state}] {name:<24s} {n_records:>6d} 条（预期 {expected}）"
              f"  运行记录: {run_id}/run.json")
    print(f"\n[INFO] 结果目录: {RESULT_ROOT}")
    print(f"[INFO] 每个算例一个子目录：{archived_filename('<geometry_id>', FOR005_NAME)}（实际输入）"
          f" + {archived_filename('<geometry_id>', FOR006_NAME)}（原始输出）"
          f" + {archived_filename('<geometry_id>', FOR022_NAME)}（Tecplot 几何外形）")
    print(f"[INFO] 气动系数不单独存表：本批已写进 <run_id>/run.json 的 conditions 段，"
          f"由 db.py record-review 按工况回填 datcom_task。几何核对、参数快照和 datcom 日志"
          f"同样以算例名开头。工作目录 {WORK_SUBDIR} 在结束后删除。")
    return 0 if failed == 0 else 1


# =============================================================================
# 直接运行入口
# =============================================================================
if __name__ == "__main__":
    sys.exit(main())
