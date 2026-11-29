# 数据库说明：`data_lib/datasets/SQLite/missile.db`

## 0 阅读指南

本文件说明这个数据库里 12 张表分别存什么、一行记录代表什么、哪段代码写它、哪段代码读它，并回答"原计划只要五个表、实际为何是十二张"。

阅读顺序建议：

1. 第 1、2 节了解数据库与表的三个基本概念；
2. 第 3 节在 30 秒内看清当前库的规模；
3. 第 4 节理解数据从输入表流入各表、再流向下一个阶段的路径；
4. 第 5 节按需查阅单张表；第 6、7 节看表与表如何配合；
5. 第 8、9 节回答"为什么不是五张"与常见疑问。

约定：`` `反引号内容` `` 表示表名、列名、取值或命令，均照字面理解；"行"指一条记录，"列"指字段；"当前"指本文件编写时的库状态。字段真值与默认值以 `scripts/db.py` 的 `SCHEMA_SQL` 为准，阶段命令见工作区根 `README.md` 第 3 节。

## 1 这个库是什么

库是一个文件：`data_lib/datasets/SQLite/missile.db`。全部内容由 12 张表组成，没有别的存储形式，也没有服务进程或账号。

它只记录三类事实：

| 类别 | 内容 | 涉及的表 |
| --- | --- | --- |
| 输入身份 | 有哪些几何、有哪些来流条件，各自的稳定标识是什么 | `geometry`、`condition` |
| 进度与产物 | 每个几何、每个工况在建模 / 网格 / 求解 / DATCOM 各跑到哪一步，产物在哪 | `geometry_state`、`mesh_task`、`cfd_task`、`datcom_task` |
| 结论与运行状态 | 每次是否通过审核、有没有待处理问题、是否被停机、进程是否还在 | `review`、`report`、`control`、`task_process`、`training_round`、`meta` |

三条必须先建立的概念：

1. **表内不保存大文件**。模型、网格、DATCOM 归档都存放在 `data_lib/runs/` 与 `data_lib/datasets/point_clouds/`，库内不存文件本身。建模与网格各存一条工作区相对路径（`geometry_state.model_path`、`mesh_task.mesh_path`）；低保真不存目录，只存 `datcom_task.run_id` 与系数，目录按 `data_lib/runs/low/<geometry_id>/<run_id>/` 推导。因此备份库文件不等于备份产物。
2. **标识由参数算出，不由人工指定**。`geometry_id` 由 16 个几何参数规范化后取哈希得到，`condition_id` 由马赫数、攻角、高度三者求得。同一组参数重复导入只会命中同一行。
3. **只有 `scripts/db.py` 能写库**。`watch.py`、`dispatch.py`、`control.py` 都通过它读写，不各自打开数据库连接，以避免并发写入冲突与半途中断的事务。

## 2 术语表

| 术语 | 含义 | 在本库中的例子 |
| --- | --- | --- |
| 表（table） | 由固定的列与任意多行组成的二维记录集 | `condition` 表 |
| 行 / 记录（row） | 表内一条数据 | `condition` 中 `C01` 那一行 |
| 列 / 字段（column） | 表内一类属性，列名与类型在建表时固定 | `condition.mach` 只能是实数 |
| 主键（PRIMARY KEY） | 能唯一确定一行的列；写入重复主键会被拒绝 | `geometry_id` 是 `geometry` 的主键 |
| 复合主键 | 由两列共同唯一确定一行 | `mesh_task` 的主键是 (`geometry_id`, `condition_id`) |
| 外键（FOREIGN KEY） | 该列的取值必须能在另一张表中找到；`foreign_keys = ON` 时由数据库强制检查 | `mesh_task.geometry_id` 必须存在于 `geometry` |
| 唯一约束（UNIQUE） | 该列的取值不得重复 | `condition` 的 (`mach`, `alpha_deg`, `altitude_m`) 组合唯一 |
| CHECK 约束 | 写入时按表达式校验取值是否合法 | `fin_section_type` 只能是 `hex` 或 `naca` |
| 规范化串（canonical） | 把参数按固定顺序、固定小数位（`%.6f`）拼成的字符串，片段之间以竖线连接，用于计算标识 | `mach=0.800000`、`alpha_deg=3.000000`、`altitude_m=0.000000` 三段拼接 |
| 哈希标识 | 对规范化串取 SHA-256 后截取前 12 位十六进制（48 bit），加前缀构成标识 | `g692bcb5d5e50`、`cc0bead8ebf3d` |
| 派生量 | 由运行结果回填、不参与标识计算的值 | `geometry.cg_x_m`（实测质心） |
| 幂等 | 同一命令重复执行，结果与执行一次相同 | 重复 `import` 只打印"已存在跳过" |
| 迁移（migration） | 把旧结构的库逐版升级到当前结构的登记函数 | `SCHEMA_MIGRATIONS` 中的 1→2、2→3、3→4、4→5、5→6 |
| `schema_version` | 库结构版本号，与代码中的 `SCHEMA_VERSION` 比对 | 当前为 6 |
| WAL | SQLite 的一种日志模式，允许读写并发 | 库里存在 `missile.db-wal`、`-shm` |
| 三态 / 四态 | 状态词表：建模表三态（`pending` / `repairing` / `queued`），按工况的三张任务表四态（多一个 `blocked`） | 见第 7 节 |
| 认领（claim） | 某个进程把一行任务标记为自己在执行，字段 `claimed_at` 非空即表示已认领 | 结束时清空 |
| 审核结论（verdict） | 审核结果，取值 `passed` / `rejected`，只存在于 `review` 表 | `review.verdict = 'rejected'` |

## 3 当前事实

| 项目 | 当前值 |
| --- | --- |
| 库文件 | `data_lib/datasets/SQLite/missile.db`（单文件） |
| 日志模式 | WAL（`-wal` / `-shm` 为运行时文件，不入版本库） |
| 连接 PRAGMA | `foreign_keys = ON`、`busy_timeout = 5000` |
| `schema_version` | `6` |
| 表数量 | 12 |
| 索引数量 | 6：`idx_cfd_task_status`、`idx_datcom_task_status`、`idx_mesh_task_status`、`idx_geometry_state_model`、`idx_report_status`、`idx_review_kind_geometry` |
| 写库入口 | 只经 `python scripts\db.py` |

行数快照（本文件编写时）：

| 表 | 行数 | 表 | 行数 |
| --- | --- | --- | --- |
| `meta` | 1 | `review` | 14 |
| `geometry` | 2 | `report` | 9 |
| `geometry_state` | 2 | `control` | 0 |
| `condition` | 4 | `task_process` | 0 |
| `mesh_task` | 8 | `training_round` | 0 |
| `cfd_task` | 8 | | |
| `datcom_task` | 8 | | |

三张任务表同为 8 行不是巧合：当前有 2 个几何与 4 个工况，任务表以"几何 × 工况"为一行粒度，2 × 4 = 8。`geometry_state` 是几何级，行数等于几何数 2。

`control`、`task_process`、`training_round` 为 0 行表示未执行过停机、当前无在跑任务、未开展训练；三张表都是"用到才写"的基础设施表。

## 4 数据在库内如何流动

### 4.1 从输入表到任务行

`data_lib/inputs/low_fidelity.csv` 与 `high_fidelity.csv`（各 23 列）经 `db.py import --table low|high` 写入：

| 步骤 | 写入的表 | 说明 |
| --- | --- | --- |
| 1 | `geometry` | 每个不同的 16 参数组合一行；已存在则跳过 |
| 2 | `condition` | 每个不同的 (马赫数, 攻角, 高度) 组合一行；已存在则跳过 |
| 3 | `datcom_task`（`--table low`）或 `cfd_task`（`--table high`） | 每对 (几何, 工况) 一行，初始状态 `pending` |

导入采用全有或全无：任一行校验失败则整批不写入。`mesh_task` 不在导入时创建，见 4.2。

### 4.2 每个阶段写哪张表

| 阶段 | 由谁执行 | 读取 | 写入 |
| --- | --- | --- | --- |
| 建模 | SpaceClaim 脚本 | `geometry` 的 16 参数 | `geometry_state`：状态、`model_path`、`model_run_id`；过审时回填 `geometry.cg_*` |
| 补建网格行 | `watch.py` 调用 `db.ensure_mesh_tasks` | 该几何在 `cfd_task` 中的工况 | 按工况补建 `mesh_task` 行（`pending`） |
| 网格 | Fluent Meshing | `geometry_state.model_path`；由 `boundary_layer.py` 算出首层高度等设计值 | `mesh_task`：`run_id`、`mesh_path`、设计值与中间量 |
| 求解 | 预留（`fluent_solution`） | `mesh_task.mesh_path` | `cfd_task`：`CL` / `CD` / `CM`、`converged`、`residual`、`run_id` |
| DATCOM | `01_batch_datcom.py` | 直接读 `datcom_task ⋈ geometry ⋈ condition`（只 SELECT，不落中间表） | `datcom_task`：`CL` / `CD` / `CM`、`run_id`（不存运行目录，系数直接入库） |
| 审核 | `review.py` 算判据，`db.py record-review` 入库 | 各阶段产物目录 | `review`；回填任务行 `review_id`，并推进任务状态（通过 `queued`、被拒 `repairing`、预算耗尽 `blocked`） |
| 失败 / 超时 / 停机 | `dispatch.py`、`watch.py`、`control.py`、`review.py` | 任务行 | `report`：问题单；`control` / `task_process` 用于停机与进程登记；自修预算耗尽时任务置 `blocked` |

一句话概括：`import` 建立身份与待办，阶段脚本填产物与状态，`review` 判是否通过，`report` 记未解决的问题。

## 5 十二张表逐表说明

每张表按同一结构说明：作用、粒度（一行代表什么）、关键列、示例、写入方、读取方。

### 5.1 `geometry`（几何身份表）

- **作用**：保存 16 个几何参数，并给每组参数一个稳定标识。
- **粒度**：一行 = 一个几何。同一组参数无论导入多少次，只有一行。
- **16 参数**：11 个长度 `L_N` `L` `D` `L_W` `C_RW` `C_TW` `B_W` `L_F` `C_RF` `C_TF` `B_F`；`fin_section_type`；该类型选中的三个剖面参数；`nose_shape`。
  - 两种剖面类型共用 `thickness_percent`；`hex` 另用 `flat_percent` 与 `le_radius`；`naca` 另用 `le_radius_index` 与 `max_thickness_tenths`。CHECK 约束保证两条分支互斥且非空。
- **关键列**：`geometry_id`（主键，`'g' + 12 位十六进制`）、`canonical`（唯一）、`label`（可读名，不参与标识）、`cg_x_m` / `cg_y_m` / `cg_z_m`（实测质心，派生量）。
- **示例**：`g692bcb5d5e50`，`L = 3.69`、`D = 0.18`、`fin_section_type = hex`、`flat_percent = 60.995`、`nose_shape = cone`。
- **写入方**：`db.py import`（导入时新增）；`db.py record-review`（模型过审时写回质心）。
- **读取方**：`db.py export` / `identify`；`dispatch.py` 拼建模命令。

### 5.2 `condition`（工况身份表）

- **作用**：保存来流条件并给出稳定标识。
- **粒度**：一行 = 一组 (马赫数, 攻角, 高度)，三者组合唯一。
- **关键列**：`condition_id`（主键，`'c' + 12 位十六进制`）、`mach`、`alpha_deg`、`altitude_m`、`canonical`、`label`。
- **注意**：`label`（如 `C01`）只编码马赫数与攻角，不含高度，不得用作主键或查表依据。
- **示例**：`cc0bead8ebf3d`，`label = C01`，`mach = 0.8`，`alpha_deg = 3.0`，`altitude_m = 0.0`。
- **写入方**：`db.py import`。
- **读取方**：`db.py export` / `identify`；三张任务表以外键引用。

### 5.3 `geometry_state`（几何级建模状态）

- **作用**：记录每个几何的建模是否完成、模型与点云文件在哪里。
- **粒度**：一行 = 一个几何（与 `geometry` 一一对应）。建模只做一次，与工况无关；网格不同，见 5.4。
- **关键列**：`model_status`（建模三态）、`model_path`、`cloud_path`、`model_run_id`、`cloud_run_id`、`claimed_at`、`repair_started_at`、`deletable`、`updated_at`。
  - `deletable`：该几何在 `cfd_task` 中的全部工况都审核通过后自动置 1，此后 `db.py gc` 可清理其模型与网格文件。
- **示例**：`g48ee1449b30c`，`model_status = queued`，`model_path = data_lib/runs/high/spaceclaim/g48ee1449b30c__shared__20261031T105042Z/g48ee1449b30c_spaceclaim.scdoc`。另一行 `g692bcb5d5e50` 为 `model_status = repairing`，`model_path` 为空（尚未产出合格模型）。
- **写入方**：`dispatch.py` / `db.py claim`（领取与状态推进）；`review.py review_model`（回填合格路径）。
- **读取方**：`dispatch.py`（网格阶段取 `model_path`）；`review.py review_mesh`（核对建模依据）。

### 5.4 `mesh_task`（网格任务）

- **作用**：记录每个 (几何, 工况) 的网格任务、边界层设计值与产物。
- **粒度**：一行 = 一个几何在一个工况下的网格。主键为 (`geometry_id`, `condition_id`)。
- **为何按工况拆分**：边界层首层高度随马赫数与特征长度变化，同一几何在不同来流下所需首层高度不同；共用一个网格会让部分工况偏离 y+ 目标。
- **关键列**：`status`（任务四态，含 `blocked`）、`run_id`、`mesh_path`、`first_height_mm`、`n_layers`、`growth_rate`、`y_plus_target`，以及可追溯中间量 `re`、`cf`、`u_tau`、`delta_m`；另有 `attempts`、`claimed_at`、`repair_started_at`、`review_id`。
- **示例**：`g48ee1449b30c` / `c7629485673f6`，`status = pending`，`first_height_mm = 0.0038`（mm），`n_layers = 42`，`growth_rate = 1.2`，`y_plus_target = 1.0`，`attempts = 1`，`mesh_path` 为空（尚未产出合格网格）。
- **写入方**：`db.ensure_mesh_tasks`（建模过审后按工况补建行）；`dispatch.py`（写入设计值与运行结果）；`db.py claim`（状态推进）。
- **读取方**：`review.py review_mesh`（按同一套公式复核设计值）；`watch.py`（僵死回收）。

### 5.5 `cfd_task`（高保真求解任务）

- **作用**：记录每个 (几何, 工况) 的 Fluent 求解任务与气动系数。
- **粒度**：一行 = 一个几何在一个工况下的一次求解任务。
- **关键列**：`status`（任务四态，含 `blocked`）、`attempts`、`CL` / `CD` / `CM`、`converged`、`residual`、`run_id`、`log_path`、`claimed_at`、`repair_started_at`、`review_id`、`origin`（`human` / `active_learning`）、`round_id`。
- **示例**：`g692bcb5d5e50` / `cc0bead8ebf3d`，`status = pending`，`origin = human`，`CL` / `CD` / `CM` 均为空。
- **现状**：8 行全部 `pending`。求解模块（`fluent_solution`）尚未实现，因此尚无系数写入；`review.py review_solution` 的判据已按约定写好，但产物不存在，运行它只会得到否决，不会记为通过。
- **写入方**：`db.py import`（建行）；求解脚本接入后写系数（当前无）；`db.py claim`（状态推进）。
- **读取方**：`db.ensure_mesh_tasks`（据此为每个工况补建网格行）；`db.refresh_deletable`（判断能否清理）。

### 5.6 `datcom_task`（低保真 DATCOM 任务）

- **作用**：记录每个 (几何, 工况) 的 DATCOM 任务与气动系数。
- **粒度**：一行 = 一个几何在一个工况下的 DATCOM 任务。
- **关键列**：`status`（任务四态，含 `blocked`）、`attempts`、`CL` / `CD` / `CM`、`run_id`、`log_path`、`claimed_at`、`repair_started_at`、`review_id`、`origin`（`human` / `active_learning`）、`round_id`；比 `cfd_task` 少 `converged` 与 `residual`（DATCOM 不输出残差与收敛标志）。
- **没有路径列**：DATCOM 系数直接写在本表的 `CL` / `CD` / `CM` 里，不再另存一张 `aero_coefficients.csv`，也不再记运行目录；要找回某批产物，用 `run_id` 定位 `data_lib/runs/low/<geometry_id>/<run_id>/`（运行记录 `run.json`、`for005/for006/for022`、几何核对与日志都在那里）。删掉 `result_dir` 就是 v6 迁移做的事。
- **状态**：与 `mesh_task` / `cfd_task` 同一套四态。审核被拒超过自修预算（`SELF_REPAIR_BUDGET` = 2）时，由 `db.py record-review` 把对应工况的行置 `blocked` 并写一条 `open` 上报单；自动流程不再领取它（`claim` 只取 `pending`），人工处理后可 `python scripts\db.py requeue --stage datcom ... --resolve-reports` 放回 `pending`。
- **示例**：`g692bcb5d5e50` / `cc0bead8ebf3d`，`status = queued`，`CL = 1.575`，`CD = 0.364`，`CM = -3.735`，`run_id = g692bcb5d5e50__shared__20261031T100718Z`，`review_id = r62bdd05db47a`。
- **注意**：一次 `datcom.exe` 调用覆盖同一几何、同一高度下的整个马赫数 × 攻角矩形，因此归档目录按几何存放，而库内仍按工况逐行登记系数。
- **写入方**：`db.py import`（建行）；`review.py review_datcom` + `db.py record-review`（审核通过时写系数与 `run_id`）；`db.py claim`（状态推进）。
- **读取方**：`01_batch_datcom.py` 直接读本表取数与来流（只 SELECT，不落中间表）；`db.py export --format cases-csv` 供人工查看整库宽表；`review.py review_datcom`。

### 5.7 `review`（审核凭证）

- **作用**：记录每一次审核的判据清单与结论，是"这一阶段通过"的唯一依据。
- **粒度**：一行 = 一次审核。同一任务被拒绝后重跑再审核，会产生新的一行，旧行保留。
- **关键列**：`review_id`（主键，`'r' + 12 位十六进制`）、`kind`（`model` / `mesh` / `solution` / `datcom`）、`geometry_id`、`condition_id`、`run_id`、`reviewer`、`verdict`（`passed` / `rejected`）、`checks_json`（每条判据的名称、是否通过、说明）、`artifact_sha256`、`attempts`。
- **示例**：`reb07eec86f5b`，`kind = mesh`，`verdict = rejected`，`attempts = 1`；同一次重跑的 `r0895e0185daf` 为 `passed`，并带 `artifact_sha256`。
- **现状**：14 行 = `datcom` 8 条通过；`mesh` 1 条通过 / 1 条拒绝；`model` 2 条通过 / 2 条拒绝。
- **写入方**：只有 `db.py record-review`。`review.py` 只读产物、只算判据，不写库。
- **读取方**：各阶段脚本查"上一次结论"；`db.py` 据此计算自修预算与推进任务状态。

### 5.8 `report`（待处理问题单）

- **作用**：记录失败、超时、停机等需要人工处理的问题，以及处理结论。
- **粒度**：一行 = 一个问题单，有"未决 → 已结"的生命周期。
- **关键列**：`report_id`（主键，`'p' + 12 位十六进制`）、`stage`（`spaceclaim` / `fluent_meshing` / `fluent_solution` / `datcom`）、`geometry_id`、`condition_id`、`attempts`、`last_error`、`review_json`、`feedback_dir`（失败包目录）、`status`（`open` / `resolved` / `dismissed`）、`resolution`、`created_at` / `resolved_at`。
- **示例**：`p4ffedd1dacb7`，`stage = spaceclaim`，`attempts = 1`，`status = resolved`，`resolution` 记录"已人工确认并重跑"一类结论。
- **现状**：9 行，其中 8 条 `resolved`、1 条 `dismissed`，涉及 `spaceclaim`、`fluent_meshing`、`fluent_solution` 三个阶段。
- **写入方**：`dispatch.py`（阶段失败、未实现阶段、领取后未启动）、`control.py stop`、`watch.py`（修理超时，按阶段 + 几何 + 工况去重）、`review.py`（自修预算耗尽）。
- **读取方**：人工排查；`db.py resolve-report` 结单。

### 5.9 `control`（启停开关）

- **作用**：按工作流、阶段、任务三级控制是否继续领取与运行。
- **粒度**：一行 = 一个开关目标。`target` 形如 `workflow:high`、`stage:fluent_meshing`、`task:<run_id>`。
- **关键列**：`target`（主键）、`state`（`running` / `paused` / `stopped`）、`reason`、`updated_at`、`updated_by`。
- **语义**：三个词是"开关"，与任务的排队状态无关。`stopped` 表示不再领取新任务，并终止 `task_process` 中在跑的进程树、把对应任务置 `repairing`。
- **读取规则**：优先级为 `task` > `stage` > `workflow`，三者都没有记录时按 `running` 处理。
- **示例（当前无行，以下为写入后的形态）**：`target = workflow:high`，`state = paused`，`reason = 人工暂停`，`updated_by = main-agent`。
- **写入方**：`control.py`、`db.py control set`。
- **读取方**：`watch.py`、`dispatch.py`（经 `effective_control` 取生效状态）。

### 5.10 `task_process`（进程登记）

- **作用**：记录哪个 `run_id` 对应哪个操作系统进程号，供停机与僵死回收使用。
- **粒度**：一行 = 一个正在运行的任务进程。任务启动时登记，结束时注销。
- **关键列**：`run_id`（主键）、`pid`、`started_at`。
- **判定规则**：`claimed_at` 非空但本表没有对应记录、且超过阈值，即视为孤儿领取并回收。
- **示例（当前无行，以下为运行期的形态）**：`run_id = g48ee1449b30c__shared__20261031T105042Z`，`pid = 23456`。
- **写入方**：`dispatch.py`（登记与注销）。
- **读取方**：`control.py stop`、`watch.py`（僵死回收）、`db.py gc` / `release-claim`。

### 5.11 `training_round`（训练轮次，预留）

- **作用**：记录主动学习轮次、数据版本、模型与指标，供追溯"某一行数据由哪一轮提出"。
- **粒度**：一行 = 一轮训练。
- **关键列**：`round_id`（主键）、`status`（`running` / `passed` / `failed` / `cancelled`）、`data_version`、`model_path`、`metrics_json`、`proposed_rows`、`log_path`、`created_at` / `finished_at`。
- **示例（当前无行，以下为运行后的形态）**：`round_id = 20261107T120000Z`，`status = passed`，`proposed_rows = 12`。
- **写入方**：`scripts/train.py`（`db.start_training_round` / `db.finish_training_round`）。
- **读取方**：`cfd_task` 与 `datcom_task` 的 `round_id` 外键引用它。

### 5.12 `meta`（元信息）

- **作用**：保存库自身的键值信息，当前只有结构版本号。
- **粒度**：一行 = 一个键。
- **关键列**：`key`（主键）、`value`。
- **示例**：`key = schema_version`，`value = 6`。
- **用法**：`db.py init` 据此判断是否需要沿 `SCHEMA_MIGRATIONS` 逐版升级；版本与代码不一致且无登记迁移时，拒绝修改结构。

## 6 表与表的关系

### 6.1 依赖方向

```text
geometry (2 行) ─┬─ 1:1 ─ geometry_state (2 行)
                 └─ 1:N ─┐
condition (4 行) ─ 1:N ──┴─ mesh_task / cfd_task / datcom_task (各 8 行)
                                        │ N:1（review_id 回指最后一次结论）
                                        ↓
                                    review (14 行，含历史结论)

report        ── 独立表，记录问题单（不设外键）
control       ── 独立表，启停开关
task_process  ── 独立表，运行期进程登记
training_round ── 被 cfd_task、datcom_task 的 round_id 引用
meta          ── 独立表，只存 schema_version
```

### 6.2 一对一与一对多

| 关系 | 含义 | 现状 |
| --- | --- | --- |
| `geometry` → `geometry_state` | 一个几何有一次建模，二者一一对应 | 2 → 2 |
| `geometry` / `condition` → 三张任务表 | 一个几何与一个工况的组合对应一行任务；2 个几何 × 4 个工况 = 8 行 | 各 8 行 |
| 任务行 → `review` | 一行任务可有多条审核记录，`review_id` 指向最后一次结论 | `review` 14 行多于任务行的最后一次结论数 |
| `cfd_task` / `datcom_task` → `training_round` | 一行任务可标记由某一轮训练提出 | 当前 `round_id` 全为空 |

### 6.3 外键清单

| 从 | 到 |
| --- | --- |
| `geometry_state.geometry_id` | `geometry.geometry_id` |
| `mesh_task.geometry_id` / `condition_id` / `review_id` | `geometry` / `condition` / `review` |
| `cfd_task.geometry_id` / `condition_id` / `review_id` / `round_id` | `geometry` / `condition` / `review` / `training_round` |
| `datcom_task.geometry_id` / `condition_id` / `review_id` / `round_id` | `geometry` / `condition` / `review` / `training_round` |

`review` 与 `report` 未声明外键：其 `geometry_id` / `condition_id` 由写库入口（`record-review`、`report` 命令）与身份表保持一致，数据库层不做强制检查。

## 7 跨表共同约定

1. **状态词分两套**：建模表 `geometry_state.model_status` 取 `pending` / `repairing` / `queued`；按工况的三张任务表（`mesh_task`、`cfd_task`、`datcom_task`）另可取值 `blocked`。
   - `pending`：待处理；
   - `repairing`：未通过，等待修理与重跑；
   - `queued`：已完成（审核通过），可被下游阶段取用；
   - `blocked`：未完成——自修预算耗尽仍不过，自动流程停手，等人工处理（仅任务表）。
   审核结论 `passed` / `rejected` 只出现在 `review.verdict`，任务表里没有"通过"这个词。
2. **防重复领取依赖两个字段**：领取是一条带条件的更新（仅当 `claimed_at` 为空时写入），并同时在 `task_process` 登记进程号。因此不需要 `running` 这类状态词。
3. **`repair_started_at` 四张任务表都有**：置 `repairing` 时写入，修理超时以此计时；离开 `repairing`（通过或落 `blocked`）即清空；为空表示不是真在修理（历史记录），不参与超时判断。
4. **`attempts` 的含义随表而变**：`mesh_task` / `cfd_task` / `datcom_task` 记该任务的尝试次数；`review` 记审核次数；`report` 记上报时的尝试次数。
5. **审核结论推动任务状态**：`verdict = passed` → 任务置 `queued`；`verdict = rejected` → 任务置 `repairing`；同一任务累计被拒超过 `SELF_REPAIR_BUDGET`（2）次时，三张任务表改置 `blocked`，并写一条 `open` 上报单（建模表仍置 `repairing` + 上报单）。

## 8 为何是十二张而不是五张

### 8.1 历史事实

表数量是分四版累加的结果，不是一次性设计：

| 版本 | 提交 | 结构变化 | 表数 |
| --- | --- | --- | --- |
| v1 | `44a239d`（2026-10-31） | 初始建库 | 11 |
| v2 | `90a4f61`（2026-11-05） | `geometry` 增加实测质心三列（派生量，不参与标识） | 11 |
| v3 | 合入 `c5437aa` | 状态词由七态收缩为三态；网格由几何级改为按工况，新增 `mesh_task` | 12 |
| v4 | `c5437aa`（2026-11-07） | 四张任务表补 `repair_started_at`；修正 v3 迁移遗留的旧网格行 | 12 |
| v5 | 本次改动 | 三张任务表的状态词加 `blocked`（未完成），重建这三张表换掉 CHECK；建模表保持三态 | 12 |
| v6 | 本次改动 | `cfd_task` / `datcom_task` 删掉 `result_dir` 列（重建两张表）：运行目录由 `run_id` 推导，低保真系数不再另存 CSV | 12 |

`scripts/db.py` 第一次进入版本库时即为 11 张表，仓库历史中不存在五表版本；`myplan.md` 的 P0 计划同样记为"建出 11 张表"。第十二张 `mesh_task` 是后续因边界层按工况设计而增设；v5 只换状态词、v6 只删一列，都不增减表。

### 8.2 五个核心表与七张附加表

若以最小业务闭环计，五个核心表为：

| 核心表 | 承担 |
| --- | --- |
| `geometry` | 几何身份 |
| `condition` | 工况身份 |
| `cfd_task` | 高保真结果与状态 |
| `datcom_task` | 低保真结果与状态 |
| `review` | 审核凭证 |

其余七张各自解决一项无法放入上述五张的需求：

| 附加表 | 对应需求 | 若强行并入核心表 |
| --- | --- | --- |
| `geometry_state` | 建模是几何级、网格是工况级，前者需要独立的状态与产物路径 | 并入 `geometry` 会让身份表随运行被反复改写；并入任务表会让同一几何的建模状态重复 N 份 |
| `mesh_task` | 边界层按 (几何, 工况) 设计，设计值与中间量需落库供复核 | 网格退回几何级会使部分工况偏离 y+ 目标；设计值没有合适的列可放 |
| `review` | 每次审核的判据清单、产物 sha256、拒绝次数 | 任务表只有一个 `status`，无法表达"哪条判据未过"与"产物是否被改动" |
| `report` | 失败与超时需要"未决 → 已结"的问题单与失败包路径 | `review` 只记单次结论，没有处理状态与处理结论 |
| `control` | 工作流 / 阶段 / 任务三级启停，含操作理由与操作人 | 任务状态词里没有"暂停"，把开关语义并入状态列会使三态失效 |
| `task_process` | `run_id` 与进程号的对应关系，供停机与僵死回收 | 进程号不属于业务身份；写入任务表会高频改写任务行，且任务结束后无残留记录 |
| `training_round` | 训练轮次与数据版本，供 `cfd_task.round_id` 引用 | 主动学习需按轮次追溯样本来源，单列无法表达一轮多行 |

结论：五张解决"参数、结果、审核"；十二张在此基础上补齐"状态与产物、按工况网格、失败上报、运行控制、进程登记、训练追溯"。增量来自四类需求（身份、状态、证据、控制），不是字段冗余。

## 9 常见问题

| 问题 | 回答 |
| --- | --- |
| 某个阶段有没有跑完，看哪里？ | 建模看 `geometry_state.model_status` 与 `model_path`；网格看 `mesh_task.status` 与 `mesh_path`；DATCOM 看 `datcom_task.status` 与 `CL` / `CD` / `CM`（目录按 `run_id` 推导，库里不存）；求解看 `cfd_task`。`status = queued` 表示该阶段已完成（审核通过），路径类列对建模 / 网格还必须非空；`status = blocked` 表示未完成，等人工处理。 |
| `queued` 是"通过"还是"等待"？ | 表示**已完成**：审核通过、可被下游阶段取用。它不表示正在运行。 |
| `blocked`（未完成）是什么？怎么处理？ | 同一任务累计被拒超过自修预算（2 次）后由 `record_review` 写入，同时生成 `open` 上报单：自动流程不再领取它。人工修好后执行 `python scripts\db.py requeue --stage <阶段> --geometry-id <id> --condition-id <id> --resolve-reports`，任务回到 `pending` 并结掉上报单。`requeue` 不清重试次数，因此放回后若再次被拒，会立刻回到 `blocked` 并重新开单。 |
| `review` 里有 `passed`，任务表里为什么没有？ | 两套词分属两层：`review.verdict` 是审核结论，任务表 `status` 是排队位置。 |
| 三张任务表为什么都是 8 行？ | 粒度是"几何 × 工况"：2 个几何 × 4 个工况。新增几何或工况后行数随之增加。 |
| 想调整几何参数怎么办？ | 修改 `data_lib/inputs/*.csv` 后重新 `import`，新参数会生成新的 `geometry_id`；不要直接改库，也不要改旧行。 |
| 库文件损坏或想重建怎么办？ | 先 `python scripts\db.py init` 建表，再对两份输入表各执行一次 `import`；任务行状态会回到 `pending`，产物仍留在 `runs/`。 |
| 想查看某个几何的全部明细？ | 用 `python scripts\db.py export --format cases-csv --out <路径>` 导出宽表，或按第 10 节的只读查询逐表查看。 |
| `data_lib/queues/` 下的指针文件还在吗？ | 已移除（删掉的是一项派生视图，不涉及表结构，schema 版本不变）：它只是库的只读视图，没有任何代码读取。交接改为直接查库——`mesh_task.status='queued'` 且 `mesh_path` 非空的行即上游交付物，同 `run_id` 的 `review` 行给出 `verdict` 与 `artifact_sha256`。相应地 `db.py export` 只剩 `cases-csv` / `index` 两种格式，`db.py check` 由 48 项减为 46 项。 |
| 能不能直接用别的工具改库？ | 不建议。写库只经 `scripts/db.py`，它负责校验、推进状态、写审核凭证；直接改库会绕过这些检查。 |

## 10 查看与校验

```powershell
# 建表（幂等；旧库沿登记迁移逐版升级，缺环节则拒绝修改结构）
python scripts\db.py init

# 自检：结构、PRAGMA、规范化、约束，共 46 项
python scripts\db.py check

# 导出只读宽表：每行 = 几何 16 参数 + 工况 3 参数 + 两个标识
python scripts\db.py export --format cases-csv --out <输出路径>
```

临时查询以不写库的方式读取，不引入其他写库进程：

```powershell
$sql = @'
import sqlite3
conn = sqlite3.connect(r"data_lib/datasets/SQLite/missile.db")
q = "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
for (name,) in conn.execute(q):
    n = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
    print(f"{name:<16}{n}")
'@
$sql | python -
```

改库的全部入口是 `scripts/db.py` 的 16 个子命令（`init` / `import` / `export` / `check` / `identify` / `centroid` / `record-review` / `report` / `resolve-report` / `requeue` / `control` / `claim` / `release-claim` / `repair-timeout` / `repair-mesh-migration` / `gc`）。哪些只读、哪些改库、各自触及哪张表，见工作区根 `README.md` 第 3.5 节的接口清单；逐个子命令的参数用 `python scripts\db.py <子命令> --help` 查看。

同目录另有 `missile.db.pre_v5.bak`（v5 迁移前的整库备份，含更早的 `missile.db.pre_v4.bak`）及其 `-shm` / `-wal`，仅作历史对照，不参与运行。

## 11 结构改动规则

1. **改结构必须升版本**：修改 `SCHEMA_SQL` 时同步提升 `SCHEMA_VERSION`，并在 `SCHEMA_MIGRATIONS` 登记"旧版 → 新版"的迁移函数；未登记的旧版本一律拒绝修改，不做猜测。
2. **版本号与结构同步推进**：迁移函数不自行写 `meta.schema_version`，由 `cmd_init` 在每一步之后落库，避免"列已补、版本仍旧"的半迁移库。
3. **SQLite 不能原地修改 CHECK 约束**：更换约束需"建新表 → 拷数据 → 改名"（v3 迁移即以此处理 `geometry_state` 与各任务表），并对迁移涉及的表逐表核对行数。
4. **写库只经 `scripts/db.py`**：任何脚本与子智能体均不直接打开数据库写入，以避免 `database is locked` 与半事务。
5. **历史记录不回填**：`runs/` 下的 `run.json` / `result.json` 与已入库的系数是当时的证据；参数变化后应新建 `geometry_id` 重跑，不改写旧行。
