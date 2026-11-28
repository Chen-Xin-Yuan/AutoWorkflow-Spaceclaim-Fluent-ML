# 工作区规则

**如果没有接收到明确指令，agent不能擅自修改AGENTS.md，并且每次修改AGENTS.md必须要弹窗人工审核**

## 不需要看、不需要维护的区域

- **下列位置在用户没有指定时既不查看、也不维护**：`.readme/`、`archive/`、`docx/`、`experiments/`、`correct.txt`。它们是历史快照、参考资料或用户自己的笔记，不属于当前工作区：不读取、不搜索、不整理、不改写，也不作为“文档与代码不一致”的整改对象。只有用户在本次请求里明确点名时，才按点名范围处理。
- 本项目的 README 曾于 2026-11-05 全部统一移到 `.readme/`：目录结构与工作区一一对应（`<目录>/README.md` ↔ `.readme/<目录>/README.md`），每个目录下只有一份 README；源与目标的对应关系、大小和 SHA-256 记在 `.readme/_manifest.json`。**迁入之后这份副本就冻结了，不需要维护**。`.readme/` 已在根 `.gitignore` 中排除，不入库。各位 README 在原目录的删除是这次暂存的结果，不是文件丢失。

- 依赖、备份与第三方项目里的 README 不搬也不改：`node_modules/`、`_deps/`、`.mesh_inspect_deps*/`、`.venv/`、`data_lib/legacy/`、`docx/skills/Fluent_skill/`、`experiments/autoCFD/`。
- `python scripts/docs.py --check` / `--write` 会自动优先读 `.readme/` 里的副本；README 移回原位后自动回到原位路径，命令不用改。参数生成块目前只存在于 `.readme/README.md`，所以 `--write` 仍会重写那一份——这是唯一允许脚本写 `.readme/` 的场合，人工一律不改；参数块搬进主 `README.md` 后这条随之失效。


## 快速了解项目

- **文档写在主 `README.md`**：要了解目录职责就和主文件夹下的README.md和`workspace.json`，具体细节看对应的代码。结构调整（新增 / 删除 / 重命名目录）**不要**再往 `.readme/` 里增删占位、也不要改它的内容；各目录自己那份 README 的收尾（按 `.readme/_manifest.json` 的映射搬回原位、补齐目录结构与参数表）统一留到项目收尾。

## 文件前部的路径与参数配置

- 所有自有代码涉及可修改的输入文件、输入文件夹、输出文件、输出文件夹或运行参数时，必须在文件前部设置清晰的“输入 / 输出 / 参数配置”区，集中定义实际使用的默认值、文件名或路径模板，方便像修改参数一样修改路径。不要只写说明而把可修改的默认值继续散落在函数或执行逻辑中。
- 配置区放在必要的 shebang、编码声明、模块说明、`from __future__` 和 import 之后、主要函数 / 类及执行逻辑之前；配置所依赖的脚本根路径须先定义。已有位于文件前部的参数表或配置类可以继续作为唯一来源，不重复维护第二份默认值。
- 文件前部说明输入输出的用途、相对路径基准、动态命名规则，以及命令行、环境变量、`workspace.json` 和本地配置等覆盖入口与优先级。必填输入不得为了集中配置而虚构默认文件；纯转发入口或无磁盘 I/O 的模块应明确说明实际配置来源或“无文件输入输出”。
- 按运行 ID、调用参数或用户选择产生的路径仍在运行时解析；不要因前置配置而固定运行目录、提前读写文件或改变原有覆盖优先级。输出路径、日志 / 报告文件名和可调参数的使用处应引用前部定义，避免多处修改。
- 保持脚本相对路径和 `workspace.json` 约定，不将本机安装路径、凭据、依赖 / 生成 / 缓存目录内容写入配置区。协议固定名称和内部常量应标明用途，不能误标为可任意修改的用户参数。


## 参数以代码为准

- **README 里的参数值永远服从当前代码**。当前参数指：各脚本前部的“输入 / 输出 / 参数配置”区、schema 默认值、以及数据库 `data_lib/datasets/SQLite/missile.db` 里的实际行。
- 发现文档与代码不一致时，一律**改文档、不改代码**。只有用户明确要求调整参数时才改参数值；“让代码迁就文档里写的数”是缺陷，不是同步。

- 参数表不得手写：由 `python scripts/docs.py --write` 从代码生成，提交前 `python scripts/docs.py --check` 必须通过。改了任何参数默认值，同一改动里必须跑 `--write` 并复验 `--check`。
- 历史证据不回填：`feedback/`、`data_lib/runs/` 下的 `run.json` / `result.json`、已入库的气动系数记录的是**当时**的参数。参数变了就建新的 `geometry_id` 重跑，不要改写旧记录去“对齐”当前值。

## 工作区边界

- 路径一律使用 `workspace.json` 与脚本相对路径。ANSYS 通过 AWP 环境变量或其支持的本地配置发现；安装路径与凭据不得出现在源码和报告里。
- 运行期的模型、网格与日志不放进代码仓库。高保真记录写到 `data_lib/runs/high/<阶段>/<运行 ID>/`，低保真 DATCOM 归档写到 `data_lib/runs/low/<geometry_id>/`；失败产物留在 `feedback` 下。几何共 16 个参数：11 个长度尺寸、翼型段类型（`hex` / `naca`）、该类型选定的三个剖面参数，以及头部形状（`cone` / `ogive`）。取值以 `data_lib/datasets/SQLite/missile.db` 里的行为准，这些行由 `data_lib/inputs/high_fidelity.csv` 与 `data_lib/inputs/low_fidelity.csv`（各 23 列）导入。翼型段类型可切换：默认六边形使用 `thickness_percent`、`flat_percent`、`le_radius`（DATCOM `SECTYP = HEX`）；NACA 选项使用 `thickness_percent`、`le_radius_index`、`max_thickness_tenths`（DATCOM `NACA-1-4-...`）。所有刻意不放进输入表的形状参数，只集中在唯一的模块 `DATCOM/scripts/missile_spec.py` 里；该模块前部是唯一的配置区，含三个翼型段参数、头部形状（`NOSE_SHAPE = "ogive"` 写 `TNOSE = OGIVE`，`"cone"` 写 `TNOSE = CONE`；不写 `TNOSE` 卡片时默认是切线卵形头，不是锥形头）、仅用于点云的尖部倒角、鳍片布局（`LE_MODE`、`FIN_PHASE`、`CRUCIFORM_COUNT`）与基准几何；模块其余部分是头部型线与翼型段方程。`DATCOM/scripts/01_batch_datcom.py` 读这张表，按 `geometry_id` 加 `altitude_m` 逐个调用一次。`DATCOM/scripts/04_pointnet_demo.py` 按 `--geometry-id` 或 `--params`（11 个长度）把点云写到 `data_lib/datasets/point_clouds/<geometry_id>/`（每个几何一个文件夹，文件夹名就是标识符；不带标识符的运行视为演示，直接平铺在根目录），翼型段与头部形状同样取自该模块。SpaceClaim 使用同样的三个翼型段参数，另加 `k_nose` 与 `k_tip`。标识符编码、置信度、加点范围、最终点云格式、求解器，以及上报后的调整权限，目前都还没有确定。
- 既有历史记录只是证据快照，不是新的验收结果。
- 迁移期间保持依赖版本以及 Git 已追踪 / 未追踪的内容不变。`_deps`（PyFluent，CPython 3.10）与 `.mesh_inspect_deps_313`（网格检查，CPython 3.13）分属不同的 Python / NumPy 环境，不得混用。
- 文件系统移动或删除之前，先校验解析出的绝对路径。回滚要使用完整且已核验的快照，遇到较新的文件应保留而不是覆盖。

