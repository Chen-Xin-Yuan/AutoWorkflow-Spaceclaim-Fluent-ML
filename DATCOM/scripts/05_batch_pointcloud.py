#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量生成点云：把库里的几何一次生成一个或多个点云模型。

一次调用可以：
    --all                     库里**全部**几何各生成一份
    -g/--geometry-id ...      只生成指定的几何（可写多个、可重复、可用逗号分隔）
    --ids-file <txt>          从清单文件读几何标识（一行一个，`#` 之后是注释）
    --list                    只列出会做哪些、已经有哪些，不运行

本脚本**不实现**生成动作：每个几何都是调用一次
`DATCOM/scripts/04_pointnet_demo.py --geometry-id <id>`（派发器
`dispatch.py --stage spaceclaim` 调的是同一个脚本），24 项几何自检、输出布局、
meta 结构全部由它决定。本脚本只负责：选几何 → 按序/并发调用 → 复核产物 → 汇总结果。

本脚本对数据库**只读**（SELECT 几何标识、11 个主尺寸、头型与翼型，用于复核产物），
不写库：`geometry_state.cloud_path` 仍由 `scripts/review.py` 在审核通过时写入。

输出（与 04 单独运行完全一致）:
    <输出根>/<geometry_id>/<geometry_id>_pointcloud.{ply,xyz,obj}
    <输出根>/<geometry_id>/<geometry_id>_pointcloud_labels.txt
    <输出根>/<geometry_id>/<geometry_id>_pointcloud_meta.json
    输出根默认 data_lib/datasets/point_clouds（可用 --outdir 改）。

用法（在项目根或任意目录均可，路径自动推导）:
    python DATCOM\\scripts\\05_batch_pointcloud.py --all
    python DATCOM\\scripts\\05_batch_pointcloud.py --all --list
    python DATCOM\\scripts\\05_batch_pointcloud.py --all --skip-existing
    python DATCOM\\scripts\\05_batch_pointcloud.py --all -n 65536 --jobs 4
    python DATCOM\\scripts\\05_batch_pointcloud.py -g g48ee1449b30c
    python DATCOM\\scripts\\05_batch_pointcloud.py -g g48ee1449b30c g14feb65e40ed --no-mesh
    python DATCOM\\scripts\\05_batch_pointcloud.py --ids-file my_ids.txt --outdir D:\\tmp\\clouds

退出码: 0 全部成功（含被 --skip-existing 跳过）/ 1 至少一个失败 / 2 参数或库错误。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

# --------------------------------------------------------------------------- #
# 输入 / 输出 / 参数配置（命令行参数覆盖这里的运行默认值）
# --------------------------------------------------------------------------- #
# 输入
#   - 几何标识来自数据库的 `geometry` 表（`--all` 取全部，否则取命令行/清单给的）；
#     库路径复用 `scripts/db.py` 的解析顺序（`--database` > 环境变量 `MISSILE_DB` >
#     `workspace.json` > 默认相对路径），这里不维护第二份默认值。
#   - 每个几何的 16 个参数由 04_pointnet_demo.py 从同一个库读取，本脚本不转手参数。
# 输出
#   - 每个几何一个目录：`<输出根>/<geometry_id>/`，目录名就是几何标识
#     （GEOMETRY_SUBDIR_TEMPLATE，与 04 一致）；文件名、meta 结构均由 04 决定。
#   - `--summary-out` 额外写一份本次结果清单（JSON），相对路径按工作区根解析。
# 路径约定：项目根 = 本脚本所在目录的上一级（DATCOM/）；工作区根 = 项目根的上一级。
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
WORKSPACE_ROOT = PROJECT_ROOT.parent
# 真正的生成器：单几何的所有参数、校验与产物都在那里，这里只当批处理外壳。
GENERATOR_SCRIPT = SCRIPT_DIR / "04_pointnet_demo.py"
# `scripts/db.py` 所在目录：库路径解析、schema 版本、工作区相对路径都复用它。
DB_SCRIPTS_DIR = WORKSPACE_ROOT / "scripts"
DATABASE_ENV = "MISSILE_DB"
# 输出根：--outdir 覆盖这里。批量入口**总是**把绝对路径显式传给 04，
# 所以本脚本与 04 的相对路径语义（相对当前工作目录）不会互相干扰。
OUTPUT_DIR = WORKSPACE_ROOT / "data_lib" / "datasets" / "point_clouds"
# 一个几何一个子目录，名字就是几何标识（与 04 的 GEOMETRY_SUBDIR_TEMPLATE 一致）。
GEOMETRY_SUBDIR_TEMPLATE = "{geometry_id}"
# 判断"这个几何已经有点云了"的凭据：04 写出的 meta 文件（review.py 用同一个 glob）。
META_GLOB = "*_meta.json"
# 并发数：每个几何一个子进程，1 = 串行（输出严格按顺序）。
DEFAULT_JOBS = 1
MAX_JOBS = 16
# 单个几何的超时（秒）。16384 点的正常耗时约 1.5 s，留足余量给 --preview / 高点数。
DEFAULT_TIMEOUT_SECONDS = 600
# 失败时从子进程输出里挑多少行尾部内容（完整输出用 -v 看）。
FAILURE_TAIL_LINES = 12
# 复核产物时允许的数值偏差（米）。库与 04 走同一份 float64，理论上应完全相等。
META_VALUE_TOLERANCE = 1e-9
# meta 文件的修改时间必须晚于"开始生成"的时刻减去这个余量，否则视为上一次留下的旧文件。
META_MTIME_SLACK_SECONDS = 1.0


# --------------------------------------------------------------------------- #
# 一、库（只读）
# --------------------------------------------------------------------------- #
def _load_db_module():
    """懒导入 `scripts/db.py`：复用它的库路径解析、SCHEMA_VERSION 与相对路径换算。"""
    if str(DB_SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(DB_SCRIPTS_DIR))
    import db  # noqa: PLC0415 —— 放在函数里，避免模块导入期就去解析库路径

    return db


def database_path(cli_value=None) -> Path:
    """库文件路径（解析顺序见 `scripts/db.py`）：读库、复核与打印共用这一处。"""
    return _load_db_module().resolve_database(cli_value)


def read_geometry_rows(db_path: Path) -> list:
    """只读打开库，取 `geometry` 表的几何标识 + 11 个主尺寸 + 翼型 / 头型。

    只 SELECT，不在生成期间占着库；取到内存后立刻关连接。
    用来在生成后复核"点云 meta 里的参数确实等于库里这只几何"。
    """
    db = _load_db_module()
    if not db_path.is_file():
        raise FileNotFoundError(
            f"找不到数据库：{db_path}\n先运行：python scripts\\db.py init")
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()
        version = row["value"] if row else None
        if version != db.SCHEMA_VERSION:
            raise ValueError(
                f"库内 schema_version={version!r} 与本工作区的 {db.SCHEMA_VERSION!r} 不一致；"
                "先运行 python scripts\\db.py init 完成迁移再生成点云。")
        columns = ", ".join(
            ["geometry_id", *db.GEOMETRY_LENGTH_KEYS, "fin_section_type", "nose_shape"])
        rows = conn.execute(
            f"SELECT {columns} FROM geometry ORDER BY geometry_id").fetchall()
    finally:
        conn.close()
    return [dict(item) for item in rows]


# --------------------------------------------------------------------------- #
# 二、要生成哪些几何
# --------------------------------------------------------------------------- #
def _split_ids(text: str) -> list:
    """把一行/一个参数里的标识拆开：逗号、空格、制表符都算分隔符。"""
    return [token for token in re.split(r"[,\s]+", text or "") if token]


def flatten_geometry_ids(groups) -> list:
    """把 `-g` 的多个分组压成一个有序去重列表（同一几何写两次只算一次）。

    `action="append"` + `nargs="+"` 让每次 `-g` 得到一个列表，这里把多个列表和
    逗号/空格分隔的写法统一拆开，所以 `-g a b`、`-g a -g b`、`-g a,b` 等价。
    """
    seen, ordered = set(), []

    def walk(value) -> None:
        if isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
            return
        for token in _split_ids(value):
            if token not in seen:
                seen.add(token)
                ordered.append(token)

    walk(groups or ())
    return ordered


def ids_from_file(path: Path) -> list:
    """从清单文件读几何标识：一行一个，`#` 之后是注释，行内也可以用逗号/空格分隔。"""
    if not path.is_file():
        raise FileNotFoundError(f"找不到几何清单：{path}")
    text = path.read_text(encoding="utf-8-sig")
    seen, ordered = set(), []
    for line in text.splitlines():
        for token in _split_ids(line.split("#", 1)[0]):
            if token not in seen:
                seen.add(token)
                ordered.append(token)
    return ordered


def select_targets(args, rows: list, known: dict) -> list:
    """按 `--all` / `-g` / `--ids-file` 选出目标几何行（顺序即调用顺序）。"""
    if args.all:
        if not rows:
            raise ValueError("库里还没有几何：先运行 python scripts\\db.py import --table low")
        return list(rows)
    if args.ids_file is not None:
        requested = ids_from_file(args.ids_file)
        source = f"几何清单 {args.ids_file.name} 给了 {len(requested)} 个标识"
    else:
        requested = flatten_geometry_ids(args.geometry_id)
        source = f"命令行给了 {len(requested)} 个几何标识"
    if not requested:
        raise ValueError(
            "没有指定要生成哪些几何：用 --all（库里全部），"
            "或 -g <geometry_id> [<geometry_id> ...]，或 --ids-file <清单>。")
    missing = [key for key in requested if key not in known]
    if missing:
        raise ValueError(
            source + "，但库里没有这些几何：" + ", ".join(missing)
            + "\n  现有几何用这条命令查："
            "python scripts\\db.py export --format cases-csv --out data_lib\\runtime\\batch_inputs\\all_cases.csv")
    return [known[key] for key in requested]


# --------------------------------------------------------------------------- #
# 三、单个几何：调用 04，然后复核产物
# --------------------------------------------------------------------------- #
def _display_path(path) -> str:
    """打印用路径：工作区内显示相对路径（与库内记录同一种写法），工作区外显示绝对路径。"""
    target = Path(path).resolve()
    try:
        return target.relative_to(WORKSPACE_ROOT.resolve()).as_posix()
    except ValueError:
        return str(target)


def _as_text(value) -> str:
    """子进程输出统一成字符串（超时异常里可能是 bytes 或 None）。"""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def existing_meta(subdir: Path) -> Path | None:
    """目录里最新的 `*_meta.json`；没有就返回 None。

    用"最新"而不是固定文件名：`--tag` 会改文件名，这里不重复 04 的命名规则。
    """
    if not subdir.is_dir():
        return None
    metas = [path for path in subdir.glob(META_GLOB) if path.is_file()]
    if not metas:
        return None
    return max(metas, key=lambda path: path.stat().st_mtime)


def generator_command(row: dict, args, outdir: Path, db_path: Path) -> list:
    """拼出 04 的命令行：显式给库、输出根与几何标识，其余开关原样转发。"""
    command = [
        sys.executable, str(GENERATOR_SCRIPT),
        "--geometry-id", row["geometry_id"],
        "--outdir", str(outdir),
        "--database", str(db_path),
    ]
    if args.tag:
        command += ["--tag", args.tag]
    if args.n_points is not None:
        command += ["-n", str(args.n_points)]
    if args.seed is not None:
        command += ["--seed", str(args.seed)]
    if args.gauss is not None:
        command += ["--gauss", str(args.gauss)]
    for flag in ("no_mesh", "preview", "nose_profile", "skip_validate"):
        if getattr(args, flag):
            command.append("--" + flag.replace("_", "-"))
    return command


def verify_meta(meta_path: Path, row: dict) -> list:
    """复核产物与库一致；返回问题列表（空 = 通过）。

    两边都只从库里取参数，所以这里查的是"文件确实写对了"：11 个主尺寸逐项相等、
    头型一致、24 项几何自检全过（`--skip-validate` 时 meta 里没有 checks，跳过该条）。
    """
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"读不出 {meta_path.name}：{exc}"]
    problems = []
    dimensions = meta.get("main_dimensions") or {}
    for key in _load_db_module().GEOMETRY_LENGTH_KEYS:
        produced = dimensions.get(key)
        try:
            same = abs(float(produced) - float(row[key])) <= META_VALUE_TOLERANCE
        except (TypeError, ValueError):
            same = False
        if not same:
            problems.append(f"{key}: 点云 {produced} ≠ 库 {row[key]}")
    produced_nose = ((meta.get("geometry") or {}).get("nose_shape") or {}).get("key")
    if produced_nose != row["nose_shape"]:
        problems.append(f"nose_shape: 点云 {produced_nose} ≠ 库 {row['nose_shape']}")
    failed = [name for name, ok in (meta.get("checks") or {}).items() if not ok]
    if failed:
        problems.append("几何自检未通过：" + ", ".join(failed))
    return problems


def _failure_detail(stdout: str, stderr: str, code: int) -> list:
    """从 04 的输出里挑失败原因：自检 FAIL / RESULT 行，再加最后几行。"""
    lines = [line.rstrip() for line in (stdout + "\n" + stderr).splitlines() if line.strip()]
    highlighted = [line for line in lines
                   if "FAIL]" in line or "RESULT:" in line or "[ERROR]" in line]
    detail = []
    for line in highlighted + lines[-FAILURE_TAIL_LINES:]:
        if line not in detail:
            detail.append(line)
    return [f"退出码 {code}"] + detail


def run_one(row: dict, args, outdir: Path, db_path: Path) -> dict:
    """生成一个几何的点云，返回这次的结果（不抛异常，成败都落在返回值里）。"""
    geometry_id = row["geometry_id"]
    subdir = outdir / GEOMETRY_SUBDIR_TEMPLATE.format(geometry_id=geometry_id)
    previous = existing_meta(subdir)
    result = {
        "geometry_id": geometry_id,
        "status": "ok",
        "seconds": 0.0,
        "exit_code": 0,
        "output_dir": _display_path(subdir),
        "meta": _display_path(previous) if previous else None,
        "problems": [],
        "stdout": "",
        "stderr": "",
    }
    if args.skip_existing and previous is not None and not verify_meta(previous, row):
        # 只有"复核通过"的旧产物才算已完成：04 在校验失败时也会写出 meta
        # （checks 里有 false），那种目录必须重跑，不能被 --skip-existing 当成已完成。
        result["status"] = "skipped"
        return result

    command = generator_command(row, args, outdir, db_path)
    environment = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command, cwd=str(WORKSPACE_ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=args.timeout, env=environment)
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        code = completed.returncode
    except subprocess.TimeoutExpired as exc:
        stdout = _as_text(exc.stdout) + f"\n超时 {args.timeout:g} 秒，已终止子进程"
        stderr = _as_text(exc.stderr)
        code = -1
    except OSError as exc:
        stdout, stderr, code = "", f"启动失败：{exc}", -1
    result["seconds"] = time.monotonic() - started
    result["exit_code"] = code
    result["stdout"], result["stderr"] = stdout, stderr

    fresh = existing_meta(subdir)
    if fresh is not None and fresh.stat().st_mtime < started - META_MTIME_SLACK_SECONDS:
        fresh = None  # 上一次留下的旧文件，这次没有写出新的
    if fresh is not None:
        result["meta"] = _display_path(fresh)
    if code != 0:
        result["status"] = "failed"
        result["problems"] = _failure_detail(stdout, stderr, code)
    elif fresh is None:
        result["status"] = "failed"
        result["problems"] = [f"退出码 0 但没有写出 {META_GLOB}：{subdir}"]
    else:
        problems = verify_meta(fresh, row)
        if problems:
            result["status"] = "failed"
            result["problems"] = problems
    return result


# --------------------------------------------------------------------------- #
# 四、输出
# --------------------------------------------------------------------------- #
def _configure_output() -> None:
    """控制台统一 UTF-8：Windows 默认 GBK，中文摘要会打成乱码或直接抛编码错误。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass


def print_plan(targets: list, outdir: Path, skip_existing: bool) -> None:
    """`--list`：只打印计划，不运行。"""
    print(f"[INFO] 输出根：{_display_path(outdir)}")
    print(f"[INFO] 共 {len(targets)} 个几何"
          + ("（复核通过的旧产物会跳过）" if skip_existing else ""))
    print(f"{'#':>4}  {'geometry_id':<14}  {'nose':<6}  {'sect':<5}  {'existing':<38}  动作")
    stale = 0
    for index, row in enumerate(targets, 1):
        subdir = outdir / GEOMETRY_SUBDIR_TEMPLATE.format(geometry_id=row["geometry_id"])
        previous = existing_meta(subdir)
        if previous is None:
            action = "生成"
        elif not verify_meta(previous, row):
            action = "跳过" if skip_existing else "覆盖"
        else:
            action = "重跑 *"
            stale += 1
        print(f"{index:>4}  {row['geometry_id']:<14}  {row['nose_shape']:<6}  "
              f"{row['fin_section_type']:<5}  "
              f"{(previous.name if previous else '-'):<38}  {action}")
    if stale:
        print(f"* {stale} 个目录已有产物，但复核不过（自检失败或参数与库不一致），"
              "不代表已完成；--skip-existing 也会重跑它们。")


def print_progress(done: int, total: int, result: dict, verbose: bool) -> None:
    """逐个几何打一行结果；失败时把它的问题一并打出来。"""
    head = f"[{done}/{total}] {result['geometry_id']}"
    if result["status"] == "ok":
        print(f"{head}  ok  {result['seconds']:.1f}s  -> {result['meta']}")
    elif result["status"] == "skipped":
        print(f"{head}  skip（已有 {result['meta']}）")
    else:
        print(f"{head}  失败  {result['seconds']:.1f}s")
        for line in result["problems"]:
            print(f"      {line}")
    if verbose and result["status"] != "skipped":
        for stream in ("stdout", "stderr"):
            text = result[stream]
            if text.strip():
                print(f"      --- {stream} ---")
                for line in text.rstrip().splitlines():
                    print(f"      {line}")
    sys.stdout.flush()


def write_summary(path: Path, args, db_path: Path, outdir: Path, results: list) -> Path:
    """把本次结果写成 JSON（相对路径按工作区根解析）。"""
    if not path.is_absolute():
        path = WORKSPACE_ROOT / path
    payload = {
        "schemaVersion": 1,
        "generatedAt": _load_db_module().utc_sql(),
        "generator": "DATCOM/scripts/05_batch_pointcloud.py",
        "stepScript": "DATCOM/scripts/04_pointnet_demo.py",
        "note": "本脚本对库只读；geometry_state.cloud_path 由 review.py 在审核通过时写入。",
        "database": _display_path(db_path),
        "outputDir": _display_path(outdir),
        "counts": {
            status: sum(1 for item in results if item["status"] == status)
            for status in ("ok", "skipped", "failed")
        },
        "results": [
            {key: item[key] for key in
             ("geometry_id", "status", "seconds", "exit_code", "output_dir", "meta", "problems")}
            for item in results
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8", newline="\n")
    return path


# --------------------------------------------------------------------------- #
# 五、命令行
# --------------------------------------------------------------------------- #
def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="05_batch_pointcloud.py",
        description="批量生成点云：库里全部几何，或指定的几何标识。")
    selection = ap.add_mutually_exclusive_group()
    selection.add_argument("--all", action="store_true",
                           help="生成库里全部几何的点云")
    selection.add_argument("-g", "--geometry-id", nargs="+", action="append", metavar="ID",
                           help="一个或多个几何标识；可重复，也可用逗号分隔")
    selection.add_argument("--ids-file", type=Path, metavar="TXT",
                           help="几何标识清单：一行一个（`#` 之后是注释，逗号/空格也可分隔）")

    ap.add_argument("--outdir", type=Path, default=None,
                    help=f"点云输出根目录，默认 {_display_path(OUTPUT_DIR)}")
    ap.add_argument("--database", type=Path, default=None,
                    help=f"库文件路径，默认取环境变量 {DATABASE_ENV} 或 workspace.json")
    ap.add_argument("--jobs", type=int, default=DEFAULT_JOBS,
                    help=f"同时跑几个子进程，1 = 串行（默认 {DEFAULT_JOBS}，上限 {MAX_JOBS}）")
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS,
                    help=f"单个几何的超时秒数（默认 {DEFAULT_TIMEOUT_SECONDS}）")
    ap.add_argument("--skip-existing", action="store_true",
                    help="已有产物且复核通过（参数一致、自检全过）的几何跳过，用于断点续跑")
    ap.add_argument("--fail-fast", action="store_true", help="第一个失败就停")
    ap.add_argument("--list", action="store_true", help="只列出会生成哪些几何，不运行")
    ap.add_argument("--summary-out", type=Path, default=None,
                    help="把本次结果写成 JSON（相对路径按工作区根解析）")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="打印每个几何的完整子进程输出")

    forward = ap.add_argument_group(
        "转发给 04_pointnet_demo.py 的开关（不给就用它自己的默认值，本脚本不重复定义）")
    forward.add_argument("-n", "--n-points", type=int, default=None,
                         help="点云点数，默认取 04 的 DEFAULT_N_POINTS")
    forward.add_argument("--seed", type=int, default=None, help="随机种子")
    forward.add_argument("--gauss", type=float, default=None, help="高斯噪声标准差（米）")
    forward.add_argument("--tag", default=None, help="文件名标签")
    forward.add_argument("--no-mesh", action="store_true", help="不导出参考网格 obj")
    forward.add_argument("--preview", action="store_true", help="渲染三视图 PNG")
    forward.add_argument("--nose-profile", action="store_true", help="渲染头锥母线放大图")
    forward.add_argument("--skip-validate", action="store_true", help="跳过 24 项几何自检")
    return ap.parse_args(argv)


# --------------------------------------------------------------------------- #
# 六、主流程
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    args = parse_args(argv)
    _configure_output()
    if not GENERATOR_SCRIPT.is_file():
        print(f"[ERROR] 找不到生成脚本：{GENERATOR_SCRIPT}")
        return 2
    if args.jobs < 1:
        print(f"[ERROR] --jobs 至少为 1（收到 {args.jobs}）")
        return 2
    if not args.all and not args.geometry_id and args.ids_file is None:
        print("[ERROR] 没有指定要生成哪些几何：用 --all，或 -g <geometry_id>，"
              "或 --ids-file <清单>。")
        return 2

    try:
        db_path = database_path(args.database)
        rows = read_geometry_rows(db_path)
        targets = select_targets(args, rows, {row["geometry_id"]: row for row in rows})
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"[ERROR] {exc}")
        return 2

    outdir = Path(args.outdir).resolve() if args.outdir else OUTPUT_DIR
    if args.list:
        print_plan(targets, outdir, args.skip_existing)
        return 0

    total = len(targets)
    workers = max(1, min(args.jobs, MAX_JOBS, total))
    print(f"[INFO] 数据库：{_display_path(db_path)}")
    print(f"[INFO] 输出根：{_display_path(outdir)}")
    print(f"[INFO] 共 {total} 个几何，并发 {workers}"
          + ("，已有产物跳过" if args.skip_existing else ""))
    started = time.monotonic()
    results: list = []
    interrupted = False
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(run_one, row, args, outdir, db_path): row
                   for row in targets}
        done = 0
        for future in as_completed(futures):
            done += 1
            result = future.result()
            results.append(result)
            print_progress(done, total, result, args.verbose)
            if result["status"] == "failed" and args.fail_fast:
                for pending in futures:
                    pending.cancel()
                interrupted = True
                break
    elapsed = time.monotonic() - started

    order = {row["geometry_id"]: index for index, row in enumerate(targets)}
    results.sort(key=lambda item: order[item["geometry_id"]])
    counts = {status: sum(1 for item in results if item["status"] == status)
              for status in ("ok", "skipped", "failed")}

    print("--- 汇总 ---")
    print(f"成功 {counts['ok']} / 跳过 {counts['skipped']} / 失败 {counts['failed']}"
          f"（共 {total} 个几何，用时 {elapsed:.1f} s）")
    if counts["failed"]:
        print("失败明细：")
        for item in results:
            if item["status"] != "failed":
                continue
            reason = item["problems"][0] if item["problems"] else "未知原因"
            print(f"  {item['geometry_id']}  {reason}")
            for line in item["problems"][1:4]:
                print(f"      {line}")
        print("  单个几何的完整输出：加 -v 只重跑那一个几何，例如 -g <geometry_id> -v")
    if interrupted:
        print("（--fail-fast：已停止，未开始的几何没有执行）")

    if args.summary_out is not None:
        path = write_summary(args.summary_out, args, db_path, outdir, results)
        print(f"结果清单 -> {_display_path(path)}")
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n[INFO] 已中断：已生成的几何保留在输出目录里，续跑用 --skip-existing。")
        raise SystemExit(130)
