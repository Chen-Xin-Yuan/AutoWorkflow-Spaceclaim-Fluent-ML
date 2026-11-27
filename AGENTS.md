# Workspace rules

## README 与 `.readme/` 暂存区

- 本项目的 README 曾于 2026-11-05 全部统一移到 `.readme/`：目录结构与工作区一一对应（`<目录>/README.md` ↔ `.readme/<目录>/README.md`），每个目录下只有一份 README；源与目标的对应关系、大小和 SHA-256 记在 `.readme/_manifest.json`。**迁入之后这份副本就冻结了**（见下条），它是一份快照，不再是文档的维护位置。
- **`.readme/` 里的文件仅供参考，不用修改**：不要用它回答、对照参数或引用内容；要了解目录职责就看代码、`workspace.json` 和数据库以及主文件夹下的README.md。
- `.readme/` 已在根 `.gitignore` 中排除，不入库。各位 README 在原目录的删除是这次暂存的结果，不是文件丢失。
- **文档写在主 `README.md`**：工作区根的 `README.md` 是当前维护的文档（单阶段手动运行接口：每个阶段的入口命令、参数、产物、验收）。阶段说明、目录职责有变化就改这里。结构调整（新增 / 删除 / 重命名目录）**不要**再往 `.readme/` 里增删占位、也不要改它的内容；各目录自己那份 README 的收尾（按 `.readme/_manifest.json` 的映射搬回原位、补齐目录结构与参数表）统一留到项目收尾。
- 依赖、备份与第三方项目里的 README 不搬也不改：`node_modules/`、`_deps/`、`.mesh_inspect_deps*/`、`.venv/`、`data_lib/legacy/`、`docx/skills/Fluent_skill/`、`experiments/autoCFD/`。
- `python scripts/docs.py --check` / `--write` 会自动优先读 `.readme/` 里的副本；README 移回原位后自动回到原位路径，命令不用改。参数生成块目前只存在于 `.readme/README.md`，所以 `--write` 仍会重写那一份——这是唯一允许脚本写 `.readme/` 的场合，人工一律不改；参数块搬进主 `README.md` 后这条随之失效。

## 文件前部的路径与参数配置

- 所有自有代码涉及可修改的输入文件、输入文件夹、输出文件、输出文件夹或运行参数时，必须在文件前部设置清晰的“输入 / 输出 / 参数配置”区，集中定义实际使用的默认值、文件名或路径模板，方便像修改参数一样修改路径。不要只写说明而把可修改的默认值继续散落在函数或执行逻辑中。
- 配置区放在必要的 shebang、编码声明、模块说明、`from __future__` 和 import 之后、主要函数 / 类及执行逻辑之前；配置所依赖的脚本根路径须先定义。已有位于文件前部的参数表或配置类可以继续作为唯一来源，不重复维护第二份默认值。
- 文件前部说明输入输出的用途、相对路径基准、动态命名规则，以及命令行、环境变量、`workspace.json` 和本地配置等覆盖入口与优先级。必填输入不得为了集中配置而虚构默认文件；纯转发入口或无磁盘 I/O 的模块应明确说明实际配置来源或“无文件输入输出”。
- 按运行 ID、调用参数或用户选择产生的路径仍在运行时解析；不要因前置配置而固定运行目录、提前读写文件或改变原有覆盖优先级。输出路径、日志 / 报告文件名和可调参数的使用处应引用前部定义，避免多处修改。
- 保持脚本相对路径和 `workspace.json` 约定，不将本机安装路径、凭据、依赖 / 生成 / 缓存目录内容写入配置区。协议固定名称和内部常量应标明用途，不能误标为可任意修改的用户参数。
- 后续新增或修改代码时同时遵守此布局，并同步适用的 README：说明写进主 `README.md`（见上节），`.readme/` 里的副本不动。

## 参数以代码为准

- **README 里的参数值永远服从当前代码**，反过来不成立。当前参数指：`workspace.json`、各脚本前部的“输入 / 输出 / 参数配置”区、schema 默认值、以及数据库 `data_lib/datasets/SQLite/missile.db` 里的实际行。
- 发现文档与代码不一致时，一律**改文档、不改代码**。只有用户明确要求调整参数时才改参数值；“让代码迁就文档里写的数”是缺陷，不是同步。
- 参数的三层优先级：**数据库里的行**（派发时显式传给各脚本）> **脚本前部配置区 / schema 默认值** > **文档文字**。文档只负责描述前两层当前是什么，不构成约束。
- 参数表不得手写：由 `python scripts/docs.py --write` 从代码生成，提交前 `python scripts/docs.py --check` 必须通过。改了任何参数默认值，同一改动里必须跑 `--write` 并复验 `--check`。
- 历史证据不回填：`feedback/`、`data_lib/runs/` 下的 `run.json` / `result.json`、已入库的气动系数记录的是**当时**的参数。参数变了就建新的 `geometry_id` 重跑，不要改写旧记录去"对齐"当前值。

## 工作区边界

- `spaceclaim` and `fluent_meshing` are independent repositories. Read each repository's own instructions before editing it.
- Keep folder structure and documentation in sync. The live document is the root `README.md` (manual-run interface: entry command, parameters, artifacts and acceptance per stage). `.readme/` is the frozen 2026-11-05 staging snapshot (see the section above): do not edit it, do not add or remove placeholders in it, and do not mirror structure changes into it. The workspace root covers the top level and one level below; every other directory documents its own direct children.
- A structure change is documented in the root `README.md`; the per-directory READMEs are restored from `.readme/` and brought up to date at project close-out, not before. Documentation that no longer matches the tree is a defect, not documentation debt. Dependency, generated and cache directories are documented too, marked as not version-controlled and not to be edited by hand.
- Use `workspace.json` and script-relative paths. Discover ANSYS through AWP variables or its supported local setup configuration; keep installation paths and credentials out of source and reports.
- Keep runtime models, meshes and logs outside code repositories. Write high-fidelity records under `data_lib/runs/high/<stage>/<run-id>/` and low-fidelity DATCOM archives under `data_lib/runs/low/<geometry_id>/`; retain failed artifacts under `feedback`. Geometry is 16 parameters: 11 length dimensions, the fin-section type (`hex` / `naca`), the three section parameters that type selects, and the nose shape (`cone` / `ogive`). The authoritative values are the rows in `data_lib/datasets/SQLite/missile.db`, imported from `data_lib/inputs/high_fidelity.csv` and `data_lib/inputs/low_fidelity.csv` (23 columns each); `data_lib/inputs/cases.csv` is a retired 18-column sample and is not an input. The section type is switchable: the default hexagon uses `thickness_percent`, `flat_percent`, and `le_radius` (DATCOM `SECTYP = HEX`); the NACA option uses `thickness_percent`, `le_radius_index`, and `max_thickness_tenths` (DATCOM `NACA-1-4-...`). Every shape parameter that is deliberately NOT in the input table lives in ONE module, `DATCOM/scripts/missile_spec.py`, whose front section is the single configuration area: the three fin-section parameters, the nose shape (`NOSE_SHAPE = "ogive"` writes `TNOSE = OGIVE`, `"cone"` writes `TNOSE = CONE`; the default when no `TNOSE` card is written is the tangent ogive, not a cone), the point-cloud-only tip fillet, the fin layout (`LE_MODE`, `FIN_PHASE`, `CRUCIFORM_COUNT`), and the baseline geometry; the rest of that module holds the nose profile and fin-section equations. `DATCOM/scripts/01_batch_datcom.py` reads the table and calls once per `geometry_id` plus `altitude_m`. `DATCOM/scripts/04_pointnet_demo.py` writes point clouds to `data_lib/datasets/point_clouds/<geometry_id>/` (one folder per geometry, the folder name is the identifier; a run without an identifier is a demo and is written flat into the root directory) from `--geometry-id` or `--params` for the 11 lengths, and takes the same airfoil section and the same nose shape from that module. SpaceClaim uses the same three fin-section parameters, plus `k_nose` and `k_tip`. Identifier encoding, confidence, added-point range, final point-cloud format, the solver, and post-report adjustment authority stay undecided.
- Existing historical records are evidence snapshots, not fresh acceptance results.
- Preserve dependency versions and Git/untracked content during migration. `_deps` (PyFluent, CPython 3.10) and `.mesh_inspect_deps_313` (mesh inspection, CPython 3.13) use different Python/NumPy environments and must not be combined.
- Validate resolved absolute paths before filesystem moves or removals. Use a complete verified snapshot for rollback, preserving newer files rather than overwriting them.
- `fluent_solution` and `ML_training` are reserved modules. `experiments/autoCFD` is retained research code and has not been validated as this workspace's solver.
- Keep SpaceClaim MCP stdout exclusively JSON-RPC. External MCP registration is outside this migration.
