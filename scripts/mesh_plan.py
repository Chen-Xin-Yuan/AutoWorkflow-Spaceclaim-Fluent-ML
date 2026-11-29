# -*- coding: utf-8 -*-
"""单工况网格调用的**准备步骤**：核对库里的几何/工况，算边界层设计值，给出全部路径。

`scripts/mesh-one.ps1` 是唯一的调用方。手工跑一次网格要做六件事——查库、算边界层、
定位模型、建暂存目录、生成 run-id、拼命令行——其中"依据"全部来自库里与
`fluent_meshing/boundary_layer.py`。本模块只做**只读**的查库与计算，把结论整理成一份
JSON 计划交给 PowerShell；真正复制模型、启动 `cmd /c`、读退出码由 PowerShell 负责。

三件本模块**不做**的事，也是手工运行与自动派发的界限：

1. 不写数据库（不调 `db.set_mesh_design`、不调 `mark_task`）：手工运行不推进任务状态，
   状态推进仍然只有 `dispatch.py` 一条路，入库仍然只有 `db.record_review` 一道闸门；
2. 不建目录、不复制文件：`runs/high/fluent_meshing/<run-id>/` 由 `mesh_runner.py` 独占
   创建，模型暂存目录由 PowerShell 独占创建，本模块只检查"还没被占用"；
3. 不启动 Fluent：PyFluent 的解释器由 `run_meshing.cmd` 自己按既有优先级解析。

因此本模块算出的每个路径都是**提案**：调用方在真正落盘前仍要按独占策略再核一次。

-------------------------------------------------------------------------------
输入 / 输出 / 参数配置
-------------------------------------------------------------------------------
输入
    `--geometry-id` / `--condition-id`   必填，库里的 `geometry.geometry_id` 与
                                        `condition.condition_id`（两段都要真实存在，
                                        且 `cfd_task` 里要有它们的组合行才认"匹配"）。
    `--model-run-id`                     可选：指定用哪一次建模运行过审的 `.scdoc`，
                                        不给就用 `geometry_state.model_path`（审核通过时
                                        写下的那一份）。
    `--mesh-run-id`                      可选：指定本次网格的 run-id；不给就按
                                        `<geometry_id>__<condition_id>__<UTC 时间戳>`
                                        由 `db.make_run_id` 生成（撞车自动顺延）。
    `--database`                         库文件路径，优先级与 `scripts/db.py` 完全一致：
                                        命令行 > 环境变量 `MISSILE_DB` > `workspace.json`。
                                        工作区根同样认 `MISSILE_WORKSPACE`。
    工作区根                             `scripts/db.py` 的 `WORKSPACE_ROOT`（本文件不重复
                                        解析），所有相对路径都相对它。
输出
    标准输出                             一行 JSON（`ensure_ascii=True`，即整行 ASCII）：
                                        成功时 `{"ok": true, ...}`，失败时
                                        `{"ok": false, "code": <机器可读>, "stage": <中文阶段>,
                                        "message": <细节>}`。之所以强制 ASCII：Windows
                                        PowerShell 5.1 按控制台代码页解码原生命令输出，
                                        非 ASCII 会变成乱码；转义后 `ConvertFrom-Json`
                                        能还原成正确的中文。
    文件                                 本模块**不写任何文件**（失败日志由
                                        `mesh-one.ps1` 写到 `MANUAL_LOG_DIR_REL`）。
    数据库                               只读：SELECT + `PRAGMA` 查询，没有 INSERT/UPDATE。
参数配置（要改口径只改这一节）
    RUNS_HIGH_REL / MODEL_STAGE_DIR_REL / MODEL_STAGE_FILENAME / MANUAL_LOG_DIR_REL /
    MESH_OUTPUT_SUFFIX / FEEDBACK_ROOT    路径与命名约定，与 `scripts/dispatch.py`、
    `fluent_meshing/workspace_runtime.py` 共用同一套；改这里要同步那几个消费方。
    HASH_REQUIRED                         模型 sha256 必须与建模审核记录一致（证据链闸门）。
    RUN_ID_PATTERN                        允许手工指定 run-id 的字符集（不含路径分隔符）。
覆盖优先级
    命令行 > 本节默认值。时间戳一律 UTC，由 `db.py` 生成。
-------------------------------------------------------------------------------
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# 脚本根路径必须先定义：下面的 import 依赖它。
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import db  # noqa: E402  （同目录 scripts/db.py：库路径、身份、run-id、指纹的唯一实现）
import dispatch  # noqa: E402  （同目录 scripts/dispatch.py：阶段目录约定 + boundary_layer 入口）

# =============================================================================
# 1. 参数配置区
# =============================================================================
# ---- 路径与命名（相对工作区根；与 dispatch.py 的阶段约定一致）----
RUNS_HIGH_REL = dispatch.RUNS_HIGH_REL                    # data_lib/runs/high
MESH_STAGE = "fluent_meshing"
SPACECLAIM_STAGE = "spaceclaim"
MODEL_STAGE_DIR_REL = dispatch.MODEL_STAGE_DIR_REL        # data_lib/runtime/model_stage
# 喂给 Fluent 的副本必须叫 `missile.scdoc`：Fluent 用文件名主干拼 face zone label
# （`missile_body` 等），主干变了 sizing 会报 Unknown exception。
MODEL_STAGE_FILENAME = dispatch.MODEL_STAGE_FILENAME
MANUAL_LOG_DIR_REL = "data_lib/runtime/logs"
MANUAL_LOG_NAME_TEMPLATE = "manual_mesh_{run_id}.log"
# 网格产物名：与 dispatch.py 传的 --out 一致（以 geometry_id 开头，一眼看出归属）。
MESH_OUTPUT_SUFFIX = "_mesh.msh.h5"
# 失败时 mesh_runner 的 supervisor 会把运行目录整体移到这个根下（默认取 workspace.json）。
FEEDBACK_ROOT = (db.load_workspace().get("feedbackRoot") or "feedback").strip("/\\")

# ---- 校验强度 ----
# 模型必须与建模审核记录的 sha256 一致：模型被 SpaceClaim 重新保存过就换了字节，
# 拿它画网格再入库等于用一份没审过的外形冒充过审产物。关掉它（False）只应作为
# 一次性排障手段，改完记得改回来。
HASH_REQUIRED = True
# 手工指定的 run-id 只允许这些字符：run-id 会被拼进目录名与 `--run-id` 参数，
# 不允许出现路径分隔符、空格或引号。
RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# ---- 失败阶段词表：`code` 给脚本判断，`stage` 给人读 ----
FAILURE_STAGES = {
    "argument": "参数不合法",
    "database_missing": "数据库文件不存在",
    "geometry_missing": "数据库中找不到几何",
    "condition_missing": "数据库中找不到工况",
    "condition_mismatch": "工况与几何不匹配",
    "geometry_state_missing": "几何没有建模状态行",
    "model_run_missing": "指定的 model_run_id 没有建模审核记录",
    "model_not_reviewed": "建模尚未通过审核",
    "model_missing": "SpaceClaim 模型不存在",
    "model_invalid": "SpaceClaim 模型不符合验收要求",
    "model_hash_mismatch": "模型 SHA256 与审核记录不一致",
    "boundary_layer_failed": "边界层参数计算失败",
    "run_id_invalid": "mesh run-id 不合法",
    "run_id_conflict": "mesh run-id 与库里已有运行号冲突",
    "run_dir_exists": "网格运行目录已存在（不覆盖）",
    "mesh_out_exists": "网格产物已存在（不覆盖）",
    "stage_dir_exists": "模型暂存目录已存在（不覆盖）",
}


class PlanError(Exception):
    """计划被拒：带机器可读的 `code` 与人读的 `stage` / `message`。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.stage = FAILURE_STAGES.get(code, code)
        self.message = message


# =============================================================================
# 2. 小工具
# =============================================================================
def display(path: Path) -> str:
    """工作区内显示相对路径，工作区外显示绝对路径（日志里两种都读得懂）。"""
    try:
        return db.workspace_rel(path)
    except ValueError:
        return str(path)


def model_review(conn, geometry_id: str, run_id: str | None):
    """取某个建模运行最新的一条审核记录（没有就返回 None）。"""
    if not run_id:
        return None
    return conn.execute(
        "SELECT verdict, artifact_sha256, created_at FROM review"
        " WHERE kind='model' AND geometry_id=? AND run_id=?"
        " ORDER BY created_at DESC LIMIT 1",
        (geometry_id, run_id),
    ).fetchone()


# =============================================================================
# 3. 三段校验：模型 / 边界层 / 路径
# =============================================================================
def resolve_model(conn, geometry_id: str, state, model_run_id: str | None,
                  warnings: list) -> dict:
    """定位喂给 Fluent 的 `.scdoc`，并按**建模审核的原有判据**核一遍。

    审核对模型产物的要求（`db._check_artifact_path` + `review.review_model`）：
    在 `data_lib/runs/high/spaceclaim/` 下、文件名以 `geometry_id` 开头、量过 SHA256。
    这里照同一条规则核，不另立标准：手工运行若放过了这些，跑出来的网格就对不上
    任何一次过审的模型。
    """
    spaceclaim_root = (db.WORKSPACE_ROOT / RUNS_HIGH_REL / SPACECLAIM_STAGE).resolve()
    source = "--model-run-id"
    if model_run_id:
        model_run_id = model_run_id.strip()
        if not RUN_ID_PATTERN.fullmatch(model_run_id):
            # run-id 会拼进路径：先挡住路径分隔符，再谈"库里有没有这一行"。
            raise PlanError(
                "argument",
                f"model_run_id 只能用字母、数字与 . _ -（不能有路径分隔符/空格）：{model_run_id!r}")
        review = model_review(conn, geometry_id, model_run_id)
        if review is None:
            raise PlanError(
                "model_run_missing",
                f"库里没有 {model_run_id} 的建模审核记录：它不是这个几何过一次审的建模运行。"
                "用 python scripts\\db.py export --format cases-csv 查可用的模型运行号，"
                "或干脆不给 --model-run-id（默认取 geometry_state.model_path）")
        if review["verdict"] != "passed":
            raise PlanError(
                "model_not_reviewed",
                f"建模运行 {model_run_id} 的审核结论是 {review['verdict']}，不是 passed："
                "先修建模，过审后再来画网格")
        path = spaceclaim_root / model_run_id / f"{geometry_id}_spaceclaim.scdoc"
        if state["model_run_id"] and state["model_run_id"] != model_run_id:
            warnings.append(
                f"本次用的是历史建模运行 {model_run_id}，"
                f"而 geometry_state 记录的是 {state['model_run_id']}")
    else:
        source = "geometry_state.model_path"
        status = state["model_status"]
        if status != "queued" or not state["model_path"]:
            raise PlanError(
                "model_not_reviewed",
                f"建模尚未通过审核（model_status={status}，model_path={state['model_path']!r}）："
                "先 python scripts\\dispatch.py --stage spaceclaim --once，"
                "再过 python scripts\\review.py --kind model --run-id <model_run_id> --record")
        path = (db.WORKSPACE_ROOT / state["model_path"]).resolve()
        model_run_id = state["model_run_id"]
        review = model_review(conn, geometry_id, model_run_id)

    if not path.is_file():
        raise PlanError(
            "model_missing",
            f"SpaceClaim 模型不存在：{display(path)}"
            + (f"（来自 model_run_id {model_run_id}）" if model_run_id else ""))
    size = path.stat().st_size
    if size <= 0:
        raise PlanError("model_invalid", f"SpaceClaim 模型是空文件：{display(path)}")
    try:
        path.relative_to(spaceclaim_root)
    except ValueError:
        raise PlanError(
            "model_invalid",
            f"模型不在 {RUNS_HIGH_REL}/{SPACECLAIM_STAGE}/ 下：{display(path)}"
            "（建模审核只认这个目录里的产物）")
    if not path.name.startswith(geometry_id):
        raise PlanError(
            "model_invalid",
            f"模型文件名必须以 {geometry_id} 开头：{path.name}（建模审核的判据之一）")

    fingerprint = db.file_fingerprint(path)
    recorded = review["artifact_sha256"] if review is not None else None
    if recorded is None:
        warnings.append(
            "没有找到这次建模运行的 sha256 审核记录：证据链无法比对，仍按原文件逐字节复制")
    elif HASH_REQUIRED and recorded != fingerprint["sha256"]:
        raise PlanError(
            "model_hash_mismatch",
            f"模型 SHA256 与审核记录不一致：{display(path)}\n"
            f"  审核记录 {recorded}\n  磁盘现值 {fingerprint['sha256']}\n"
            "  说明模型在审核之后被重新保存过（SpaceClaim 界面保存、读取器写回缓存都会改字节）。"
            "先重跑建模并重新审核，再用新模型画网格。")
    return {
        "runId": model_run_id or "",
        "path": str(path),
        "relPath": fingerprint["rel_path"],
        "size": size,
        "sha256": fingerprint["sha256"],
        "reviewSha256": recorded,
        "source": source,
    }


def design_for_condition(conn, geometry_id: str, condition_id: str):
    """按该工况算边界层设计值：**只调用** `fluent_meshing/boundary_layer.py`。

    这里不复制任何一个公式，也不给固定默认值兜底：同一几何不同马赫数的首层高度差
    一个量级，用固定值画出来的网格必然有工况落在 y+ 目标之外。算不出来就报错。
    """
    module = dispatch._boundary_layer_module()
    try:
        return module.design_for_condition(conn, geometry_id, condition_id)
    except Exception as exc:                              # noqa: BLE001
        raise PlanError(
            "boundary_layer_failed",
            f"边界层参数计算失败（boundary_layer.py 按该工况算不出设计值）："
            f"{type(exc).__name__}: {exc}")


def resolve_paths(conn, geometry_id: str, condition_id: str,
                  mesh_run_id: str | None, warnings: list) -> dict:
    """生成/校验 run-id 与四个路径，并确认它们都还没被占用（独占创建策略）。"""
    taken = db.taken_run_ids(conn)
    if mesh_run_id:
        run_id = mesh_run_id.strip()
        if not RUN_ID_PATTERN.fullmatch(run_id):
            raise PlanError(
                "run_id_invalid",
                f"mesh run-id 只能用字母、数字与 . _ -（不能有路径分隔符/空格）：{mesh_run_id!r}")
        if run_id in taken:
            raise PlanError(
                "run_id_conflict",
                f"run-id {run_id} 已经被库里某次运行用掉：换一个（留空则自动生成）")
    else:
        run_id = db.make_run_id(geometry_id, condition_id, taken)

    prefix = f"{geometry_id}__{condition_id or db.SHARED_CONDITION_ID}__"
    if not run_id.startswith(prefix):
        warnings.append(
            f"run-id 不是 {prefix}<时间戳> 的约定形式：派发器按这个前缀生成，"
            "按 run-id 反查任务时也按它解析")

    run_dir = db.WORKSPACE_ROOT / RUNS_HIGH_REL / MESH_STAGE / run_id
    mesh_out = run_dir / f"{geometry_id}{MESH_OUTPUT_SUFFIX}"
    stage_root = db.WORKSPACE_ROOT / MODEL_STAGE_DIR_REL
    stage_dir = stage_root / run_id
    feedback_dir = db.WORKSPACE_ROOT / FEEDBACK_ROOT / MESH_STAGE / run_id
    manual_log = db.WORKSPACE_ROOT / MANUAL_LOG_DIR_REL / MANUAL_LOG_NAME_TEMPLATE.format(
        run_id=run_id)

    if run_dir.exists():
        raise PlanError(
            "run_dir_exists",
            f"网格运行目录已存在：{display(run_dir)}（run 目录独占创建，绝不覆盖；换一个 run-id）")
    if mesh_out.exists():
        raise PlanError(
            "mesh_out_exists",
            f"网格产物已存在：{display(mesh_out)}（不覆盖已有产物）")
    if stage_dir.exists():
        raise PlanError(
            "stage_dir_exists",
            f"模型暂存目录已存在：{display(stage_dir)}（不动上一次的暂存副本；"
            "换一个 run-id，或人工确认后删掉它）")
    return {
        "runId": run_id,
        "runsRoot": str(db.WORKSPACE_ROOT / RUNS_HIGH_REL / MESH_STAGE),
        "runDir": str(run_dir),
        "meshOut": str(mesh_out),
        "stageRoot": str(stage_root),
        "stageDir": str(stage_dir),
        "stagedModel": str(stage_dir / MODEL_STAGE_FILENAME),
        "feedbackDir": str(feedback_dir),
        "manualLog": str(manual_log),
    }


# =============================================================================
# 4. 组装计划
# =============================================================================
def plan(geometry_id: str, condition_id: str, model_run_id: str | None = None,
         mesh_run_id: str | None = None, database: str | None = None) -> dict:
    """只读地生成一次单工况网格的运行计划（失败抛 `PlanError`）。"""
    geometry_id = (geometry_id or "").strip()
    condition_id = (condition_id or "").strip()
    if not geometry_id or not condition_id:
        raise PlanError("argument", "geometry_id 与 condition_id 都必须给：-GeometryId / -ConditionId")

    database_path = db.resolve_database(database)
    if not database_path.is_file():
        raise PlanError(
            "database_missing",
            f"数据库不存在：{database_path}（先跑 python scripts\\db.py init，再 import 输入表）")

    conn = db.connect(database_path)
    try:
        geometry = conn.execute(
            "SELECT * FROM geometry WHERE geometry_id=?", (geometry_id,)).fetchone()
        if geometry is None:
            raise PlanError(
                "geometry_missing",
                f"库里没有几何 {geometry_id}：先用 python scripts\\db.py export --format cases-csv 查 id，"
                "或 import 输入表把几何入库")
        condition = conn.execute(
            "SELECT * FROM condition WHERE condition_id=?", (condition_id,)).fetchone()
        if condition is None:
            raise PlanError(
                "condition_missing",
                f"库里没有工况 {condition_id}：先用 python scripts\\db.py export --format cases-csv 查 id")
        linked = conn.execute(
            "SELECT status, run_id FROM cfd_task"
            " WHERE geometry_id=? AND condition_id=?", (geometry_id, condition_id)).fetchone()
        if linked is None:
            raise PlanError(
                "condition_mismatch",
                f"cfd_task 里没有 {geometry_id} / {condition_id} 这一行："
                "该工况不属于这个几何（或这个几何还没入库）。"
                "工况必须属于该几何才能画网格，不要拿两个不同的 id 拼在一起")
        state = conn.execute(
            "SELECT * FROM geometry_state WHERE geometry_id=?", (geometry_id,)).fetchone()
        if state is None:
            raise PlanError(
                "geometry_state_missing",
                f"geometry_state 里没有 {geometry_id}：库不完整，先跑 python scripts\\db.py check")

        warnings: list[str] = []
        model = resolve_model(conn, geometry_id, state, model_run_id, warnings)
        design = design_for_condition(conn, geometry_id, condition_id)
        paths = resolve_paths(conn, geometry_id, condition_id, mesh_run_id, warnings)

        mesh_task = conn.execute(
            "SELECT status, run_id, mesh_path FROM mesh_task"
            " WHERE geometry_id=? AND condition_id=?", (geometry_id, condition_id)).fetchone()
        if mesh_task is None:
            warnings.append(
                "库里还没有这条网格任务行（mesh_task）：手工运行照样能跑，但它不进数据库；"
                "要让它进自动流程，先跑 python scripts\\watch.py --once 建行")
        elif mesh_task["status"] != "pending":
            warnings.append(
                f"这条网格任务的库内状态是 {mesh_task['status']}（不是 pending）："
                "手工重跑不改库内状态，产物只作为证据")
    finally:
        conn.close()

    # ---- 边界层设计值：as_dict() 全量入计划，命令行参数格式与 dispatch.py 一致 ----
    boundary_layer = design.as_dict()
    return {
        "ok": True,
        "schemaVersion": 1,
        "geometryId": geometry_id,
        "conditionId": condition_id,
        "geometryLabel": geometry["label"],
        "conditionLabel": condition["label"],
        "condition": {
            "mach": float(condition["mach"]),
            "alphaDeg": float(condition["alpha_deg"]),
            "altitudeM": float(condition["altitude_m"]),
        },
        "runId": paths["runId"],
        "model": model,
        "paths": paths,
        "boundaryLayer": boundary_layer,
        # 传给 run_meshing.cmd 的四个边界层参数（格式与 dispatch.py 逐字一致，
        # 保证手工运行与派发器送进去的是同一个数）
        "cli": {
            "firstHeight": f"{design.first_height_mm:.6g}",
            "layers": str(int(design.n_layers)),
            "growthRate": f"{design.growth_rate:g}",
            "yPlusTarget": f"{design.y_plus_target:g}",
        },
        "task": {
            "cfdStatus": linked["status"],
            "cfdRunId": linked["run_id"],
            "meshStatus": mesh_task["status"] if mesh_task is not None else None,
            "meshRunId": mesh_task["run_id"] if mesh_task is not None else None,
            "meshPath": mesh_task["mesh_path"] if mesh_task is not None else None,
        },
        "warnings": warnings,
    }


# =============================================================================
# 5. 命令行
# =============================================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mesh_plan.py",
        description="单工况网格的只读准备：核对库里的几何/工况、算边界层、给出路径（不写库、不建目录、不启动 Fluent）。",
    )
    parser.add_argument("--geometry-id", required=True, help="geometry 表的 geometry_id")
    parser.add_argument("--condition-id", required=True, help="condition 表的 condition_id")
    parser.add_argument("--model-run-id",
                        help="指定用哪一次建模运行过审的 .scdoc；默认取 geometry_state.model_path")
    parser.add_argument("--mesh-run-id", help="指定本次网格 run-id；默认 <geometry_id>__<condition_id>__<时间戳>")
    parser.add_argument("--database", help="库文件路径（默认取 workspace.json 的 database 字段）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload = plan(args.geometry_id, args.condition_id, args.model_run_id,
                       args.mesh_run_id, args.database)
    except PlanError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "stage": exc.stage,
                          "message": exc.message}, ensure_ascii=True))
        return 2
    except SystemExit as exc:                             # db.connect 的"库不存在"
        print(json.dumps({"ok": False, "code": "database_missing", "stage": "数据库文件不存在",
                          "message": str(exc)}, ensure_ascii=True))
        return 2
    except Exception as exc:                              # noqa: BLE001
        print(json.dumps({"ok": False, "code": "unexpected",
                          "stage": "生成运行计划时出现未预期的异常",
                          "message": f"{type(exc).__name__}: {exc}"}, ensure_ascii=True))
        return 3
    # ensure_ascii=True：整行 ASCII，PowerShell 5.1 按控制台代码页解码也不会乱码。
    print(json.dumps(payload, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
