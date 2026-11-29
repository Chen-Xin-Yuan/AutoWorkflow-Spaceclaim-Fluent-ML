# 导弹气动流水线 · 使用手册

本文说明如何将数值写入输入表，并在 PowerShell 中按顺序执行命令完成整个流程——建库 → 建模 → 网格生成 → DATCOM 低保真气动，并明确各步骤的产物位置与通过判据。

- 本文主要涉及**手工运行**；派发、审核与自动排队的关键指令集中在 §7.5，脚本索引在附录 A / 附录 B。
- 所有命令都在**工作区根目录**（`D:\2_my_sci_train`）执行；脚本通过 `__file__` 推导路径，不依赖当前目录。
- **参数以代码为准**：本文所列默认值来自各脚本前部的「输入 / 输出 / 参数配置」区、schema 默认值与数据库中的实际行。发现文档和代码不一致时改文档，不改代码。
- ANSYS 安装位置一律从 `AWP_ROOT<数字>` / `AWP_ROOT` / 本机 setup 配置解析，**不得将安装路径写入命令行或本文**。

---

## 0. 全流程一览

| # | 步骤 | 说明 | 命令入口 | 产物根 |
| --- | --- | --- | --- | --- |
| 1 | 写输入表 | 在 `data_lib\inputs\*.csv` 中填写 23 列数值 | 手工编辑（Excel / 记事本） | `data_lib\inputs\` |
| 2 | 入库 | 表 → `missile.db`，同时计算 `geometry_id` / `condition_id` | `python scripts\db.py import` | `data_lib\datasets\SQLite\missile.db` |
| 3 | 建模 | 16 个几何参数 → SpaceClaim 模型 `.scdoc` | `node spaceclaim\scripts\missile.mjs` | `data_lib\runs\high\spaceclaim\<run-id>\` |
| 4 | 网格生成 | `.scdoc` → Fluent 网格 `.msh.h5`（按工况计算边界层） | `cmd /c fluent_meshing\run_meshing.cmd`；单工况调试推荐 `.\scripts\mesh-one.ps1`（§5.6） | `data_lib\runs\high\fluent_meshing\<run-id>\` |
| 5 | 低保真气动 | 几何 + 来流 → DATCOM 系数（派发链路由 `db.py record-review` 写进 `datcom_task`） | `python DATCOM\scripts\01_batch_datcom.py` | `data_lib\runs\low\<geometry_id>\` |
| 6 | 高保真求解 | 网格 + 工况 → CFD 系数 | **脚本未实现**（见 §8） | `data_lib\runs\high\fluent_solution\` |

两条关键事实：

1. **第 5 步与第 3、4 步互相独立**：DATCOM 只用数据库里的几何参数和来流，不读模型、不读网格。若只需气动数据，可在入库后直接执行第 5 步。
2. **入库仅写入数据库，不生成模型、不生成网格**：`import --table low` 只写 `datcom_task`，`--table high` 只写 `cfd_task`。后续每一步都需要手工执行命令（派发器执行的是同样的命令）。

---

## 1. 环境准备（只做一次）

| 组件 | 要求 | 怎么配 |
| --- | --- | --- |
| 操作系统 | Windows | — |
| Python（管线 / DATCOM） | 3.13，装 `pandas` / `numpy` / `matplotlib` | PATH 里的 `python` 即可（本机 3.13.14 / pandas 3.0.5）；`scripts\db.py` 只用标准库。**不要**在只装了 Web 框架的虚拟环境（如 `multiagents_workbench\.venv`）里跑 DATCOM / 点云，见 §6 的解释器要求 |
| Node.js | 18+（SpaceClaim 建模） | `node -v` 能出版本；`spaceclaim\node_modules` 要已就位（`cd spaceclaim; npm install`） |
| ANSYS SpaceClaim | 2024 R1（本机实测 `AWP_ROOT241`） | 由 `AWP_ROOT<数字>` 解析，或跑一次首次配置（见下） |
| ANSYS Fluent | 2024 R1，需要 `AWP_ROOT241` | 环境变量设好 |
| Python 3.10/3.11 | 跑 Fluent Meshing（PyFluent 装在 `fluent_meshing\_deps`） | 路径写进 `fluent_meshing\.python-path`（gitignore，见下文） |
| Python 3.13 + `h5py` | 独立复核网格（`.mesh_inspect_deps_313`） | 路径写进 `fluent_meshing\.mesh-inspect-python` |
| DATCOM | **不需要装**，`DATCOM\datcom_bin\datcom.exe` 随仓库带 | 确认该文件存在即可 |

**SpaceClaim 首次配置**（在 `spaceclaim` 目录里跑一次，把本机安装位置记进 `%LOCALAPPDATA%\ansys-scdmdoc-mcp\config.json`）：

```powershell
cd spaceclaim
npm install          # 只第一次需要
npm run setup        # 打开本机配置页：选一个 AWP，或手填 SpaceClaim.exe
cd ..
```

解析顺序（没有配置文件也能跑，只要设了环境变量）：`SCDM_EXECUTABLE` > 本机配置 > `AWP_ROOT<版本>` > `AWP_ROOT`。都没有时报 `SpaceClaim.exe not found`。

**两个解释器配置文件**（都在 `fluent_meshing\`，都被 gitignore，换机器必须重建）：

```powershell
# 写 PyFluent 用的 3.10/3.11 解释器（一行，绝对路径）
Set-Content fluent_meshing\.python-path 'D:\ProgarmFile\Python310\python.exe'

# 写网格复核用的 3.13 解释器（一行，绝对路径；h5py 在 .mesh_inspect_deps_313 里）
Set-Content fluent_meshing\.mesh-inspect-python 'C:\Users\<你>\AppData\Local\Programs\Python\Python313\python.exe'
```

也可以不改文件，用环境变量临时指定：`FLUENT_MESH_PYTHON`、`MESH_INSPECT_PYTHON`。

**控制台编码**：本机 PowerShell 是 cp936（GBK）。

- 报 `'gbk' codec can't encode character ...`：某行输出里有 GBK 编不出来的字符。先 `$env:PYTHONUTF8=1` 再跑。
- 中文打印成 `�����Ŀ¼` 这种乱码：脚本按 UTF-8 输出、控制台按 GBK 解释。先 `chcp 65001` 再跑（只影响显示，不影响产物文件——产物一律是 UTF-8）。

---

## 2. 第 1 步：写输入表

输入表是**唯一的人工数值入口**。两张表结构完全一样（23 列），只是流向不同：

| 文件 | 列数 | `import --table` | 任务表 | 使用方 |
| --- | --- | --- | --- | --- |
| `data_lib\inputs\low_fidelity.csv` | 23 | `low` | `datcom_task` | DATCOM 低保真气动（§7） |
| `data_lib\inputs\high_fidelity.csv` | 23 | `high` | `cfd_task` | Fluent 求解（§8，脚本未实现） |

### 2.1 23 列是什么

| 列 | 单位 | 含义 |
| --- | --- | --- |
| `L_N` | m | 鼻锥长度（落到 `$AXIBOD LNOSE`） |
| `L` | m | 轴向总长（也是边界层设计用的特征长度；`LCENTR = L - L_N`） |
| `D` | m | 机身直径（`DNOSE` / `DCENTR` / `LREF`） |
| `L_W` | m | 前舵轴向位置（`$FINSET1 XLE`） |
| `C_RW` | m | 前舵根弦 |
| `C_TW` | m | 前舵梢弦（小于 0.001 m 会被自动抬到 0.001 m 并给提示） |
| `B_W` | m | 前舵展长 |
| `L_F` | m | 后舵轴向位置 |
| `C_RF` | m | 后舵根弦 |
| `C_TF` | m | 后舵梢弦 |
| `B_F` | m | 后舵展长 |
| `fin_section_type` | — | 翼型种类：`hex`（六边形）或 `naca`。**必填** |
| `thickness_percent` | % | 最大厚度占当地弦长百分比（两种翼型都用） |
| `flat_percent` | % | **仅 `hex`**：平直段占弦长百分比（决定 LFLATU / LMAXU） |
| `le_radius` | m | **仅 `hex`**：前缘圆角半径（只进 DATCOM 与几何身份，不进 SpaceClaim） |
| `le_radius_index` | 整数 0–9 | **仅 `naca`**：前缘半径指数 |
| `max_thickness_tenths` | 整数 2–6 | **仅 `naca`**：NACA 四位码的厚度数字 |
| `nose_shape` | — | 头型：`cone`（锥）或 `ogive`（切线卵形）。**必填** |
| `mach` | — | 马赫数，不能为负 |
| `alpha_deg` | 度 | 攻角 |
| `altitude_m` | m | 高度（DATCOM 按这个高度出大气参数） |
| `origin` | — | `human`（默认，留空也算）或 `active_learning` |
| `label` | — | 工况标签，建议写 `C01`、`C02`……便于在产物中识别 |

要点：

- **一行 = 一个几何 × 一个来流**。同一个几何要 4 个攻角就写 4 行，前 18 列保持不变。
- `hex` 和 `naca` 的六个翼型列**互斥**：`hex` 行只填 `thickness_percent` / `flat_percent` / `le_radius`，`naca` 行只填 `thickness_percent` / `le_radius_index` / `max_thickness_tenths`，另一组留空。混写会被数据库的 CHECK 约束挡住。
- 数值会被**量化到 6 位小数**再算身份哈希：改第 7 位小数不会产生新几何，改第 6 位就会。
- 文件编码必须是 **UTF-8 带 BOM、CRLF**。用 Excel 直接存 `.csv` 就是这个格式；用记事本存要选“带有 BOM 的 UTF-8”。
- 表头**不能改名、不能删列**（列顺序可以不变就最好不变；读入按列名匹配，多余列会被忽略并提示）。

### 2.2 先校验，再入库

入库前先执行试运行：

```powershell
python scripts\db.py import --table low --dry-run
```

正常输出（当前表内容）：

```text
试运行（未写库）：D:\2_my_sci_train\data_lib\inputs\low_fidelity.csv
  读入 4 行 → datcom_task
  新增几何 1、新增工况 4、新增任务 4、已存在跳过 0
```

`--dry-run` 里的数字只统计**文件里**有多少个几何 / 工况 / 任务组合，不查库；所以同一份表反复试运行，数字都是这一份表的。真实 `import` 打的才是「新增 vs 已存在」——同一份表导第二遍会变成「新增 0 / 已存在跳过 4」。

只要有一行不合格，脚本**整份不写**（退出码 2），并打印第几行错在哪。常见拒绝原因：

| 报错 | 原因 |
| --- | --- |
| `缺少参数 fin_section_type` / `nose_shape` | 这两列不能空，且只能取 `hex` / `naca`、`cone` / `ogive` |
| `参数 le_radius_index 必须是整数` | NACA 的三个参数里 `le_radius_index`、`max_thickness_tenths` 必须是整数 |
| `参数 thickness_percent 必须在 [0, 40] 内` | 超范围；`flat_percent` 是 [0, 100] |
| `输入表缺少列：…` | 表头被改了或少了列，按 §2.1 补回 23 列 |

### 2.3 只想验证一组几何参数、不想碰表

把 16 个参数和来流各写成一份 JSON 文件，直接问库要 `geometry_id` / `condition_id`：

```powershell
# geom.json：16 个参数（hex 用 flat_percent + le_radius；naca 换成 le_radius_index + max_thickness_tenths）
# {"L_N":0.49,"L":3.69,"D":0.18,"L_W":1.72,"C_RW":0.23,"C_TW":0.06,"B_W":0.23,
#  "L_F":3.2,"C_RF":0.38,"C_TF":0.19,"B_F":0.22,"fin_section_type":"hex",
#  "thickness_percent":4.462,"flat_percent":64.6,"le_radius":0.05,"nose_shape":"cone"}
# cond.json：{"mach":0.8,"alpha_deg":4,"altitude_m":0}

python scripts\db.py identify --geometry-file D:\tmp\geom.json --condition-file D:\tmp\cond.json
```

输出是几何 / 工况的规范串和两个 id（这套参数对应 `g48ee1449b30c` / `c808b07935e6d`）。**必须用文件传**：PowerShell 调外部程序时会吃掉内联 JSON 里的双引号，`--geometry-json '{"L":3.69}'` 一定报 `Expecting property name enclosed in double quotes`。

---

## 3. 第 2 步：建库、入库、移植数据库

### 3.1 三个命令

```powershell
python scripts\db.py init                 # 建表（幂等；库文件不存在时会新建）
python scripts\db.py import --table low   # 导入低保真表 → datcom_task
python scripts\db.py import --table high  # 导入高保真表 → cfd_task
python scripts\db.py check                # 46 项自检，全过才说明库是健康的
```

- `init` 会建 12 张表、6 个索引，并写入 `schema_version`（当前 5）。**幂等**，可重复执行；旧版本数据库会沿登记的迁移链逐版升级，缺少任一环节即拒绝修改结构。
- `import` 是**追加型 + 幂等**：再导一次同样的表，结果是「新增几何 0、新增工况 0、新增任务 0、已存在跳过 4」。它不会删行、不会清状态、不会动已有记录。
- `import` 要求库已存在，所以新机器顺序是 `init` → `import`。
- `check` 里的项包括：WAL / 外键 / `integrity_check`、表与索引齐全、schema 版本、状态词表（建模三态 / 任务四态）、`mesh_task` 按工况唯一、`geometry_id` 与冻结值一致、钳位在哈希之前……当前 46 项全过。

### 3.2 "移植数据库"到底移植什么

数据库即一个文件：`data_lib\datasets\SQLite\missile.db`（约 200 KB）。有两种方式：

**A. 整库迁移（推荐，保留全部历史）**

```powershell
# 正常关闭后只有 missile.db 一个文件；看到 -wal / -shm 说明还有连接没关，等它退干净再拷
Copy-Item data_lib\datasets\SQLite\missile.db D:\backup\missile.db

# 新机器：放进同样的相对路径即可，路径由 workspace.json 的 database 字段决定
```

**B. 从输入表重建（只有几何 / 工况 / 任务）**

```powershell
python scripts\db.py init
python scripts\db.py import --table low
python scripts\db.py import --table high
python scripts\db.py check
```

两者的差别如下：

| | A 整库复制 | B 从表重建 |
| --- | --- | --- |
| 几何 / 工况 / 任务行 | ✅ | ✅ 输入表参数相同即可重算出相同 id |
| `geometry_id` / `condition_id` | ✅ 不变 | ✅ 不变（由参数哈希，与库无关） |
| 模型 / 网格路径、`review` 审核史、`report` 上报单、运行史 | ✅ | ❌ 不保留 |
| 迁移中的旧备份 | ⚠️ 目录里 `missile.db.pre_v4.bak`、`missile.db.bak_pre_v4-*` 是升级前的快照，**不得作为输入使用** | — |

**库路径优先级**：`--database <path>` > 环境变量 `MISSILE_DB` > `workspace.json` 的 `database` 字段。工作区根同理：环境变量 `MISSILE_WORKSPACE` > `scripts/` 的上一级。因此迁移到新机器时，只要目录结构一致，`workspace.json` 无需修改。

### 3.3 从库中取数（手工运行的参数来源）

逐条抄写 16 个参数容易出错。三步即可自动拼装：

```powershell
$g = "g48ee1449b30c"                       # 目标几何

# ① 把任务表导成一张宽表：每行 = 几何 16 参数 + 来流 3 参数 + 两个 id
python scripts\db.py export --format cases-csv --out data_lib\runtime\batch_inputs\all_cases.csv

# ② 导入 PowerShell，按 geometry_id 取第一行（同一几何的多行仅来流不同，前 18 列相同）
$rows = Import-Csv data_lib\runtime\batch_inputs\all_cases.csv
$r    = $rows | Where-Object { $_.geometry_id -eq $g } | Select-Object -First 1
$r | Format-List geometry_id, L_N, L, D, fin_section_type, nose_shape, Ma, alpha_deg, altitude_m

# ③ 后续步骤见 §4、§5：可将 $r.L、$r.L_N 等直接作为变量使用
```

这张导出表是**只读视图**，每次 `export` 都会整张重写；`geometry_id` / `condition_id` 由库按参数算出，不得手工修改，也不得将其作为输入再次导入。

### 3.3.1 如何查询参数对应的 id

`import` 不会打印 id（它只报新增/已存在的条数），id 由参数哈希生成，无法目视判断。可通过导出表查询：

```powershell
$rows = Import-Csv data_lib\runtime\batch_inputs\all_cases.csv
# 列出全部几何
$rows | Select-Object -Property geometry_id, L, fin_section_type, nose_shape -Unique | Format-Table
# 列出全部工况
$rows | Select-Object -Property condition_id, label, Ma, alpha_deg, altitude_m -Unique | Format-Table
# 列出指定几何可用的工况
$rows | Where-Object { $_.geometry_id -eq "g48ee1449b30c" } |
        Select-Object condition_id, label, Ma, alpha_deg, altitude_m | Format-Table
```

`label` 即输入表中填写的 `C01`、`C02`……需要运行某一工况时，使用该行对应的 `condition_id`。

`export` 还有 `--format index`（写 `data_lib\index.json` 只读索引，手工运行不需要）。加 `--status all|pending|repairing|queued|blocked` 可仅导出指定状态的行（默认 `all`）。

### 3.4 修改数值的方式

**改表 → 重新 `import` → 重新 `export`**。不得修改导出的 CSV，也不得直接修改数据库中的数值：

- 改了任一几何参数 → 算出来的是**新** `geometry_id`，旧模型 / 旧网格仍然挂在旧 id 下（这是设计，不是 bug：历史证据不回填）。
- 改了来流（马赫 / 攻角 / 高度）→ 生成新 `condition_id`，仅新增若干任务行，几何不变。
- 需要重新执行已过审的任务 → `python scripts\db.py requeue --help`（手工运行不需要，索引见附录 B）。

⚠️ **从输入表删除行不会删除库中的行**：`import` 为追加型，从 CSV 中删除某一行后，对应的几何 / 工况 / 任务仍保留在库中，`export` 仍会导出。当前即处于该状态：两张输入表各只含 1 个几何（`g48ee1449b30c`），库中却有 2 个几何——`g692bcb5d5e50` 是更早版本的表留下的历史行，执行 DATCOM 时仍会被一并导出（因此需要 2 次 `datcom.exe`）。如需删除，需要另行执行写库操作（`db.py` 目前没有删行子命令），手工运行阶段建议仅增不删。

### 3.5 `db.py` 的接口清单（哪些命令会改库）

`db.py` 是唯一写库入口，其子命令分两类：只读命令不改库，写库命令会改动数据。全局参数 `--database <路径>` 对所有子命令生效，取库顺序为 `--database` > 环境变量 `MISSILE_DB` > `workspace.json` 的 `database` 字段。

只读命令（不写库，适合查询与核对）：

| 子命令 | 作用 | 常用写法 |
| --- | --- | --- |
| `check` | 结构、PRAGMA、规范化、约束自检，共 46 项 | `python scripts\db.py check` |
| `identify` | 由参数算 `geometry_id` / `condition_id`，不写库；内联 JSON 在 Windows 下会丢引号，改用 JSON 文件 | `python scripts\db.py identify --geometry-file <g.json> --condition-file <c.json>` |
| `centroid` | 读回 SpaceClaim 实测质心（`geometry.cg_*`） | `python scripts\db.py centroid --geometry-id g48ee1449b30c` |
| `export` | 导出只读视图：`cases-csv`（宽表）、`index`（索引 JSON） | `python scripts\db.py export --format cases-csv --out data_lib\runtime\batch_inputs\all_cases.csv` |

写库命令（会改动数据，"触及的表"一列说明影响范围）：

| 子命令 | 触及的表 | 作用 | 常用写法 |
| --- | --- | --- | --- |
| `init` | 全部（建表与迁移） | 建表、沿迁移链逐版升级、写 `meta.schema_version`；幂等，可重复执行 | `python scripts\db.py init` |
| `import` | `geometry`、`geometry_state`、`condition`，以及 `cfd_task`（`--table high`）或 `datcom_task`（`--table low`） | 导入 23 列输入表；追加型、幂等；`--dry-run` 只校验不写库 | `python scripts\db.py import --table low` |
| `record-review` | `review`、对应任务表、`geometry_state`（模型过审时另写 `geometry.cg_*`）、`report` | 唯一审核入库入口：写审核凭证、推进状态、回填产物或系数；自修预算耗尽时把任务置 `blocked` 并开上报单 | `python scripts\db.py record-review --file data_lib\runtime\reviews\mesh_<run_id>.json` |
| `report` | `report` | 手工写一条问题单（失败、超时、待人工处理） | `python scripts\db.py report --stage datcom --geometry-id <id> --run-id <run_id> --error "..."` |
| `resolve-report` | `report` | 结单：写 `resolution` 与 `status`（`resolved` / `dismissed`），保留原记录 | `python scripts\db.py resolve-report --report-id <id> --resolution "已修复"` |
| `requeue` | 对应任务表、`report`（结单时）、`task_process`（清领取） | 把一行放回 `pending`（含 `blocked` 行），可同时结掉它的上报单；不改产物、不清审核历史与重试次数 | `python scripts\db.py requeue --stage fluent_meshing --geometry-id <id> --condition-id <id> --resolve-reports --reason "重新计算"` |
| `control` | `control` | 写启停开关（`workflow:` / `stage:` / `task:` 三级） | `python scripts\db.py control set --target stage:datcom --state paused --reason "..."` |
| `claim` | 对应任务表（`claimed_at`、`run_id`）、`task_process`（pid 登记） | 原子领取一条 `pending` 行；正常由 `watch.py` / `dispatch.py` 调用 | `python scripts\db.py claim --stage fluent_meshing --limit 1` |
| `release-claim` | 对应任务表、`task_process`、`report` | 放弃一次作废的领取：清 `claimed_at`、注销 pid、任务回 `pending`、开上报单 | `python scripts\db.py release-claim --run-id <run_id>` |
| `repair-timeout` | `report` | 扫描 `repairing` 超时的行，按阶段 + 几何 + 工况去重写上报单；不改变任务进度 | `python scripts\db.py repair-timeout --timeout 1800` |
| `repair-mesh-migration` | `mesh_task` | 一次性数据修正：把未按工况验证的旧网格行改回 `pending` 并清空路径与运行号 | `python scripts\db.py repair-mesh-migration` |
| `gc` | `geometry_state`、`mesh_task`，并删除磁盘产物 | 清理"全部工况已通过"的几何产物；默认只列出将要删除的文件，加 `--apply` 才真删 | `python scripts\db.py gc`（确认后加 `--apply`） |

使用规则：

- 手工运行阶段只需 `init`、`import`、`export`、`check` 四个命令；其余命令服务于审核、派发与故障处理。
- 任何脚本与子智能体均不直接打开 SQLite 写入，一律经上表命令，以免出现 `database is locked` 与半途中断的事务。
- 状态只由 `review.py` 判定、`db.py record-review` 入库；不得用其它方式改写任务状态。
- `requeue` 不清零重试次数：已被置 `blocked` 的任务放回 `pending` 后若再次被拒，会立刻回到 `blocked` 并重新开上报单。

---

## 4. 第 3 步：SpaceClaim 建模

**入口**：`spaceclaim\scripts\missile.mjs`（在 `spaceclaim` 目录内等价于 `npm run missile`）

### 4.1 命令

参数取自数据库，每次运行一个几何：

```powershell
# —— 变量：几何 id 从 §3.3 的导出表中选取；时间戳一律 UTC
$g     = "g48ee1449b30c"
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd'T'HHmmss'Z'")
$runId = "${g}__shared__$stamp"        # 几何级产物，中段写 shared
$csv   = "data_lib\runtime\batch_inputs\all_cases.csv"
python scripts\db.py export --format cases-csv --out $csv | Out-Null
$r     = Import-Csv $csv | Where-Object { $_.geometry_id -eq $g } | Select-Object -First 1
$fin   = @{ hex = "hexagon"; naca = "naca" }[$r.fin_section_type]

# —— 拼命令：11 个主尺寸 + 翼型 + 头型
$modelArgs = @(
  "spaceclaim\scripts\missile.mjs",
  "--out",  "data_lib\runs\high\spaceclaim",
  "--run-id", $runId,
  "--name",  "${g}_spaceclaim.scdoc",
  "--L_N", $r.L_N, "--L", $r.L, "--D", $r.D, "--L_W", $r.L_W,
  "--C_RW", $r.C_RW, "--C_TW", $r.C_TW, "--B_W", $r.B_W,
  "--L_F", $r.L_F, "--C_RF", $r.C_RF, "--C_TF", $r.C_TF, "--B_F", $r.B_F,
  "--fin_section", $fin,
  "--thickness_percent", $r.thickness_percent,
  "--nose_shape", $r.nose_shape
)
if ($r.fin_section_type -eq "hex") {
  $modelArgs += @("--flat_percent", $r.flat_percent)
} else {
  $modelArgs += @("--le_radius_index", $r.le_radius_index,
                  "--max_thickness_tenths", $r.max_thickness_tenths)
}

node @modelArgs
"exit=$LASTEXITCODE"
```

也可以直接传开关参数（省略即取默认值）：

```powershell
node spaceclaim\scripts\missile.mjs --L 3.69 --D 0.18 --thickness_percent 4.462 --flat_percent 64.6 --out D:\tmp\try
node spaceclaim\scripts\missile.mjs --list                 # 列出全部开关 / 默认值 / 优化区间（JSON，不启动 SpaceClaim）
node spaceclaim\scripts\missile.mjs --generate-only --out D:\tmp\gen   # 只写 params.json + model.py，不启动（最快的调试方式）
node spaceclaim\scripts\missile.mjs --preset data_lib\runs\high\spaceclaim\<run-id>\params.json   # 复用上一次运行的参数
```

### 4.2 参数从哪里来

| 类别 | 开关 | 来源 |
| --- | --- | --- |
| 16 个几何参数 | `--L_N` `--L` `--D` `--L_W` `--C_RW` `--C_TW` `--B_W` `--L_F` `--C_RF` `--C_TF` `--B_F` `--thickness_percent` `--flat_percent`（hex）/ `--le_radius_index`、`--max_thickness_tenths`（naca） `--fin_section` `--nose_shape` | 数据库的 `geometry` 行 |
| 建模实现参数 | `--k_nose`(0.005) `--k_tip`(0.002) `--fin_phase` `--root_overlap` `--le_mode` | `DATCOM\scripts\missile_spec.py` 的配置区 |
| 流场域参数 | `--enclosure_shape` `--enclosure_radius` `--enclosure_front` `--enclosure_back` `--boi_radius` `--boi_front` `--boi_back` `--model_placement` `--model_offset` | 同上；网格阶段直接用它们生成的命名选择（`missile-boi` 等），调整网格参数时优先修改此处 |
| 运行控制 | `--out`（默认 `data_lib/runs/high/spaceclaim`） `--run-id`（默认自生成 `run-<UTC>-<8位hex>`） `--name`（默认 `missile.scdoc`） `--timeout`（300000 ms） `--generate-only` `--json` | 命令行 |

**命名约定**：产物文件名建议 `<geometry_id>_spaceclaim.scdoc`（审核要求以 `geometry_id` 开头）；仅手工运行且不入库时文件名可自行指定；但在下一步输入 Fluent 之前必须复制为 `missile.scdoc`（原因见 §5.2）。

当前实现范围：`nose_shape` 只有 `cone`；`le_mode` 只有 `trailing_aligned`；`fin_section` 支持 `naca` 与 `hexagon`。

### 4.3 产物

`data_lib\runs\high\spaceclaim\<run-id>\` 下：

| 文件 | 内容 |
| --- | --- |
| `<name>.scdoc` | 模型本体（下一步的输入） |
| `params.json` | 本次实际生效的全套参数（含推导出的 `hex_flat_start/end`、实际用到的圆角半径） |
| `model.py` | 交给 SpaceClaim 执行的 SCDM Python |
| `run.json` | `status` + `verification.runtimeVerified` + 产物清单（含 sha256） |
| `result.json` | 实测体积 / 面积 / 整弹质心 `measurements.centerOfMassM`（弹尖起算） |
| `diagnostic.txt` | 仅在报错时生成，第一条异常即为根因 |

`request.json`、预览图与 `error.txt` 不保留。

### 4.4 验收

控制台逐条打印 `通过/失败  判据  :: 详情`，最后一行输出产物目录。退出码：

| 退出码 | 含义 |
| --- | --- |
| `0` | 通过（几何自洽、实体数、体积/面积变化均在阈值内） |
| `1` | 验收未通过（产物保留在运行目录，查看 `run.json` 中的失败判据） |
| `2` | 参数非法或调用错误 |

常见失败原因：`flat_percent` 取值过低会使尾缘圆角被钳制到下限，并留下无法删除的小碎面（实测 `flat_percent` 60.995 会留下 24 个碎面）；此时应将 `flat_percent` 调整回 64.6 附近后重跑。**几何参数改变后必须重新建模，不得跨 id 复用旧模型。**

### 4.5 点云

`DATCOM\scripts\04_pointnet_demo.py` 生成导弹外形点云，并做 24 项几何自检（头锥母线与球冠相切、翼根贴合圆柱段、参考网格封闭等）。几何**只从库读**（16 个参数含翼型/头型），所以点云、DATCOM 卡片、SpaceClaim 模型是同一个外形。

```powershell
# 按库里的几何生成（推荐）：产物落到 data_lib\datasets\point_clouds\<geometry_id>\
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g

# 只给 11 个主尺寸（JSON，字段名与输入表一致）；翼型/头型取 missile_spec.py 的默认值
python DATCOM\scripts\04_pointnet_demo.py --params my_case.json

# 常用开关
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g -n 65536         # 点数（默认 16384）
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g --seed 7         # 换一组采样（默认 0）
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g --gauss 0.0002   # 高斯噪声标准差（米，默认 0）
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g --preview         # 额外渲染三视图 PNG
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g --nose-profile    # 头锥母线放大图（核对锥顶倒角）
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g --no-mesh         # 不导出参考网格 obj
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g --skip-validate   # 跳过 24 项几何自检
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g --tag demo_a      # 改文件名标签
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g --outdir <根目录> # 换输出根（仍会建 <geometry_id> 子目录）
python DATCOM\scripts\04_pointnet_demo.py --geometry-id $g --database <库>   # 换库文件

# 演示模式：既不读库也不读表，用脚本内的基准几何，文件直接平铺在输出根目录
python DATCOM\scripts\04_pointnet_demo.py
```

一个几何一个目录，目录名就是几何标识；文件名前缀由 `--tag` 决定，默认 `<geometry_id>_pointcloud`。`--outdir` 给相对路径时按**当前工作目录**解析（不是工作区根），默认是 `data_lib\datasets\point_clouds`。

#### 批量生成（库里的全部几何 / 指定的几个几何）

`DATCOM\scripts\05_batch_pointcloud.py` 是批处理外壳：它只负责**选几何 → 逐个调用 `04_pointnet_demo.py --geometry-id <id>` → 复核产物 → 汇总**。生成逻辑、点数、24 项自检、目录与文件名全部由 04 决定（派发器调的是同一个脚本），本脚本不定义第二份参数。

```powershell
# 库里的全部几何各生成一份（一个几何一个目录）
python DATCOM\scripts\05_batch_pointcloud.py --all

# 先看会做哪些、哪些已经算过（不运行、不写盘）
python DATCOM\scripts\05_batch_pointcloud.py --all --list

# 断点续跑：已有产物且复核通过的几何跳过
python DATCOM\scripts\05_batch_pointcloud.py --all --skip-existing

# 只生成指定的几何：可写多个、可重复、也可逗号分隔
python DATCOM\scripts\05_batch_pointcloud.py -g g48ee1449b30c
python DATCOM\scripts\05_batch_pointcloud.py -g g48ee1449b30c g14feb65e40ed --no-mesh
python DATCOM\scripts\05_batch_pointcloud.py -g g48ee1449b30c,g14feb65e40ed

# 从清单文件读几何标识（一行一个；`#` 之后是注释，行内也可用逗号 / 空格分隔）
python DATCOM\scripts\05_batch_pointcloud.py --ids-file my_ids.txt

# 常用组合：点数 / 并发 / 换输出根 / 写结果清单
python DATCOM\scripts\05_batch_pointcloud.py --all -n 65536 --jobs 4
python DATCOM\scripts\05_batch_pointcloud.py --all --outdir D:\tmp\clouds
python DATCOM\scripts\05_batch_pointcloud.py --all --summary-out data_lib\runtime\pointcloud\summary.json
```

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--all` | — | 库里全部几何；与 `-g` / `--ids-file` 三选一，必须给一个 |
| `-g` / `--geometry-id <id...>` | — | 指定几何：可写多个、可重复、可逗号分隔 |
| `--ids-file <txt>` | — | 从清单文件读几何标识 |
| `--list` | 关 | 只打印计划（每个几何的现有产物与动作），不运行 |
| `--skip-existing` | 关 | 已有产物**且复核通过**的跳过；复核不过的照样重跑（04 校验失败时也会写 meta，不能当成已完成） |
| `--outdir <dir>` | `data_lib\datasets\point_clouds` | 输出根；相对路径按**当前工作目录**解析，传给 04 前已转成绝对路径 |
| `--database <db>` | 同 §3 的库路径优先级 | 只读打开，本脚本不写库 |
| `--jobs <n>` | 1 | 同时跑几个子进程（上限 16）；`1` 时输出严格按顺序 |
| `--timeout <s>` | 600 | 单个几何的超时，超时即判该几何失败 |
| `--fail-fast` | 关 | 第一个失败就停，未开始的几何不执行 |
| `--summary-out <json>` | 不写 | 本次结果清单；相对路径按**工作区根**解析 |
| `-v` / `--verbose` | 关 | 打印每个几何的完整子进程输出 |
| `-n` / `--seed` / `--gauss` / `--tag` / `--no-mesh` / `--preview` / `--nose-profile` / `--skip-validate` | 不给即用 04 的默认值 | 原样转发给 `04_pointnet_demo.py` |

退出码：`0` 全部成功（含跳过）/ `1` 至少一个几何失败 / `2` 参数或库错误（此时不写任何产物）。

生成后逐个**复核**产物：`<geometry_id>_meta.json` 里的 11 个主尺寸与库内该几何逐项相等、头型一致、24 项自检全过，任一不满足即判该几何失败（失败目录保留，便于查证；`--list` 会把它标成「重跑」）。数据库只读——`geometry_state.cloud_path` 仍由 `review.py` 在审核通过时写入。

| 文件 | 内容 |
| --- | --- |
| `<tag>.ply` / `<tag>.xyz` | 点云（二进制 PLY / 文本 XYZ） |
| `<tag>_labels.txt` | 每点的部件标签：0 头锥 / 1 圆柱弹身 / 2 尾端面 / 3 前组舵面 / 4 后组舵面 |
| `<tag>_meta.json` | 生成参数、几何摘要、采样分配与 24 项自检结论 |
| `<tag>.obj` | 参考网格（`--no-mesh` 时不生成；演示模式叫 `missile_surface.obj`） |
| `preview_missile.png` | 三视图（仅 `--preview`） |
| `nose_tip_profile.png` | 头锥母线放大图（仅 `--nose-profile`） |

走派发链路时，建模审核要求点云存在，`dispatch.py --stage spaceclaim` 会自动调用这个脚本（带 `--geometry-id`），产物同样落在 `data_lib\datasets\point_clouds\<geometry_id>\`。

它需要 `numpy`（`--preview` / `--nose-profile` 还要 `matplotlib`），请用 PATH 里的 3.13 运行，解释器要求同 §6。

---

## 5. 第 4 步：Fluent Meshing 网格生成

网格**按工况分别生成**：同一几何在不同马赫数下边界层首层高度相差一个量级，共用一份网格必然有工况落在 y+ 目标之外。因此每次运行对应一个几何 × 一个工况。

日常单工况调试用**一个**入口就够：`.\scripts\mesh-one.ps1 -GeometryId <g> -ConditionId <c>`（见 §5.6）。它把下面 5.1–5.5 的每一步串起来，并读回验收结论；5.1–5.5 说明的仍是每一步在做什么、产物在哪，手工分步执行时照此操作。

### 5.1 计算该工况的边界层设计值

公式与参数只有一份：`fluent_meshing\boundary_layer.py`。手工运行时直接从库中计算（与派发器使用同一函数，保证审核比对的是同一组数值）：

```powershell
$cid = "cc0bead8ebf3d"      # 工况 id，取自 §3.3 的导出表
$blJson = python -c "import sys,json;sys.path.insert(0,'fluent_meshing');sys.path.insert(0,'scripts');import db,boundary_layer as bl;conn=db.connect(db.resolve_database(None));print(json.dumps(bl.design_for_condition(conn,sys.argv[1],sys.argv[2]).as_dict()))" $g $cid
$bl = $blJson | ConvertFrom-Json
"首层高度 $($bl.first_height_mm) mm / $($bl.n_layers) 层 / 增长率 $($bl.growth_rate) / y+ $($bl.y_plus_target)"
```

如只需查看公式，可不连库（纯标准库，PATH 中的 `python` 即可执行）：

```powershell
python fluent_meshing\boundary_layer.py --length 3.69 --mach 0.8 --altitude 0
python fluent_meshing\boundary_layer.py --describe      # 只打印参数与公式出处
```

设计值来源：由 ISA 标准大气计算密度 / 温度 / 声速 / 黏度 → Reynolds → Schlichting 平板 Cf → 壁面剪切 → 摩擦速度 → 首层高度 ≈ 2 × 质心距离 y。默认 `y+ = 1.0`、增长率 `1.2`、层数钳制在 `[8, 60]`。L = 3.69 m、Ma 0.8、海拔 0 m 的设计结果为 **首层 0.00383 mm、42 层、堆叠厚度 40.5 mm**。

### 5.2 准备输入 Fluent 的模型副本

**文件名主干必须为 `missile`**：Fluent 以文件名主干拼接 face zone label，而 `Add Local Sizing` 要的 label 是写死的 `missile_body`、`missile_nose`、`missile_nose_tip`、`missile_fin`、`missile-boi`。直接输入 `<geometry_id>_spaceclaim.scdoc` 会得到 `<geometry_id>_spaceclaim-missile_body` 一类的 label，sizing 阶段报 Unknown exception。

因此需先将已通过验收或刚生成的模型复制为 `missile.scdoc`，放入独立的暂存目录：

```powershell
$src = "data_lib\runs\high\spaceclaim\$runId\${g}_spaceclaim.scdoc"
$staged = "data_lib\runtime\model_stage\$runId\missile.scdoc"
New-Item -ItemType Directory -Force (Split-Path $staged) | Out-Null
Copy-Item $src $staged
```

这样做还有一项好处：**原始 `.scdoc` 保持只读**。SpaceClaim 文档一旦被重新保存（界面打开后保存、读取器写回缓存），字节内容即改变，`run.json` 中的 sha256 随之失配，证据链失效。

### 5.3 执行网格生成

`.cmd` 必须经 `cmd /c` 启动：

```powershell
$meshRunId = "${g}__${cid}__$stamp"           # 网格按工况生成，中段为 condition_id
$meshOut   = "data_lib\runs\high\fluent_meshing\$meshRunId\${g}_mesh.msh.h5"

cmd /c fluent_meshing\run_meshing.cmd `
    --geometry $staged `
    --run-id   $meshRunId `
    --out      $meshOut `
    --condition-id $cid `
    --first-height $bl.first_height_mm `
    --layers       $bl.n_layers `
    --growth-rate  $bl.growth_rate `
    --y-plus-target $bl.y_plus_target
"exit=$LASTEXITCODE"
```

最小调用（全部使用默认值，产物名为 `missile_mesh.msh.h5`）：

```powershell
cmd /c fluent_meshing\run_meshing.cmd --geometry D:\stage\missile.scdoc
```

分段调试：运行到指定步骤停止，便于打开界面检查。

```powershell
cmd /c fluent_meshing\run_meshing.cmd --geometry D:\stage\missile.scdoc `
    --stop-after sizing --show-gui --keep-fluent
```

### 5.4 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--geometry <file>` | **必填** | 导入的 `.scdoc`（文件名主干必须是 `missile`） |
| `-n` / `--processors <n>` | 12 | Fluent 进程数（非线程数，一进程对应一物理核） |
| `--run-id <id>` | 自生成 | 运行目录位于 `data_lib\runs\high\fluent_meshing\<id>\` |
| `--run-dir <dir>` | 自生成 | 显式运行目录，必须**不存在**；优先级高于 `--run-id` |
| `--out <file>` | `<run-dir>/missile_mesh.msh.h5` | 网格产物路径，必须**不存在**（脚本不覆盖已有文件） |
| `--first-height <mm>` / `--layers <n>` / `--growth-rate <g>` / `--y-plus-target <y+>` | 不传则回落到 `mesh_missile.py` 的 `P_BOUNDARY_LAYER` 固定值（`FirstHeight` 0.07 mm、12 层、增长率 1.2）——该值仅供手工调试，**按工况算出的设计值必须显式传入** | 边界层设计值；手工运行时按 §5.1 计算后传入 |
| `--condition-id <id>` | 不传 | 仅写入产物记录，供审核核对“该网格对应哪个工况” |
| `--start-timeout <s>` | 300 | 等待 Fluent 启动就绪 |
| `--timeout <s>` | 900 | 整个网格流程总时限（超时终止整棵进程树） |
| `--keep-fluent` | 关 | 结束时保留 Fluent 会话（配合 `--show-gui` 手工检查） |
| `--show-gui` | 关 | 显示 Fluent 界面 |
| `--draw-size-control <true\|false>` | true | 局部尺寸控制是否画尺寸框 |
| `--stop-after <step>` | 不设 | `import` / `sizing` / `surface` / `describe` / `share` / `regions` / `update-regions` / `bl` / `volume` |

**解释器**：`FLUENT_MESH_PYTHON` > `fluent_meshing\.python-path` > `%LOCALAPPDATA%\Programs\Python\Python310|311` > `py -0p` 中发现的 3.10/3.11。启动器将 `PYTHONPATH` 指向 `fluent_meshing\_deps`（PyFluent 安装于此，**不支持 3.13**）。Fluent 固定为 2024 R1，需要 `AWP_ROOT241`。

### 5.5 产物与验收

运行目录 `data_lib\runs\high\fluent_meshing\<run-id>\`：`request.json`、`pipeline.log`、`quality.json`、`quality-native.json`、`validation.trn`、`completed_workflow.wft`（或 `stopped_workflow.wft` / `failed_workflow.wft`）、`supervisor.log`、`run.json`、`mesh-inspection.json`、网格文件本体。

stdout 最后一行为 JSON：`{"status","runId","runDir","verification"}`。`PASSED` 要求两道**独立**检查全部通过：

1. worker 内检查：正交质量下限、边界 zone `inlet`/`outlet`/`wall`、唯一的非空流体 cell zone、导弹壁面 zone 非空；
2. 主管进程用**另一个隔离环境**（`.mesh_inspect_deps_313` + `.mesh-inspect-python`）重新读取写出的 `.msh.h5`，核对单元数与 zone 名。

第 2 道检查缺少解释器时会直接判为 `FAILED`（`isolated mesh-inspection interpreter is not configured`），因此 §1 中的两份解释器配置文件必须存在。退出码：`0` = `PASSED` / `STOPPED`，`1` = 失败（含超时、验收不过），`2` = 运行目录创建失败。

**单独复核一个网格文件**（不启动 Fluent）：

```powershell
cmd /c fluent_meshing\mesh_check.cmd data_lib\runs\high\fluent_meshing\<run-id>\<geometry_id>_mesh.msh.h5
```

辅助排查工具：

| 命令 | 用途 |
| --- | --- |
| `python fluent_meshing\tools\probe_regions.py --geometry <file.scdoc> [-n N]` | 启动会话并打印导入后的 label / region / zone 名称，用于排查命名问题 |
| `python fluent_meshing\tools\compare_with_reference.py <new.wft> [<ref.wft>]` | 将生成的 workflow 与历史参考逐任务对比 |

### 5.6 一条命令完成单工况网格：`scripts\mesh-one.ps1`

§5.1–5.3 是"手工分步"的做法。日常单工况调试用这一个入口，它按库里的
`(geometry_id, condition_id)` 把 5.1–5.3 全做完，并读回验收结论：

```powershell
.\scripts\mesh-one.ps1 `
    -GeometryId  "g48ee1449b30c" `
    -ConditionId "cc0bead8ebf3d"
```

`-ModelRunId` 可省略（默认取 `geometry_state.model_path`，即建模审核通过时写下的那份）。

若本机执行策略是 `Restricted`（很多机器默认如此），改成
`powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\mesh-one.ps1 -GeometryId <g> -ConditionId <c>`
即可，与 `run.ps1` 的处理方式相同（见 §10）。

它依次做这些事（`-PlanOnly` 只做第 1–5 步的核对与计算外加路径检查，不复制模型、不启动 Fluent）：

1. **核对参数**：`-GeometryId` 与 `-ConditionId` 都必须给（这里没有默认工况）；
2. **查库**：几何 / 工况都必须存在，且 `cfd_task` 里有这对组合——**工况必须属于该几何**，
   两个 id 随便拼会在这里被挡住；
3. **定位模型**：默认 `geometry_state.model_path`；`-ModelRunId` 可指定某个过审的历史建模运行；
4. **按原有验收要求核模型**：在 `data_lib\runs\high\spaceclaim\` 下、文件名以 `geometry_id`
   开头、非空，且 **SHA256 与建模审核记录一致**（模型在审核后被重新保存过就直接拒绝，
   证据链不能断）；
5. **算边界层**：调 `fluent_meshing\boundary_layer.py` 的 `design_for_condition` 按该工况
   算首层高度 / 层数 / 增长率 / y+，公式只有那一份，PowerShell 里没有第二套；
6. **生成 run-id 与路径**：默认 `<geometry_id>__<condition_id>__<UTC 时间戳>`，网格产物
   `<geometry_id>_mesh.msh.h5`（与 `dispatch.py` 同名同目录）；运行目录 / 网格文件 / 暂存目录
   三者只要已存在就报错，绝不覆盖；
7. **复制模型**：建独占的暂存目录，复制成 **`missile.scdoc`**（主干必须是 `missile`，见 §5.2），
   复制完再核一次 SHA256；原始 `.scdoc` 全程只读；
8. **启动 Fluent**：`cmd /c call ...run_meshing.cmd`，透传 `--condition-id` / `--first-height` /
   `--layers` / `--growth-rate` / `--y-plus-target`（格式与 `dispatch.py` 逐个参数一致），
   并取到 Fluent Meshing 的退出码；
9. **判验收**：读 `run.json` / `quality.json` / `mesh-inspection.json`，判定 `PASSED` /
   `FAILED` / `STOPPED`，失败时指出失败阶段（超时 / 质量检查 / 独立复核）；
10. **汇总**：打印 geometry / condition / 两个 run-id、模型路径、网格输出、首层高度、层数、
    增长率、目标 y+、退出码、最终验收状态、日志位置，并写一份手工运行记录。

**参数**

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `-GeometryId` | **必填** | `geometry` 表的 `geometry_id` |
| `-ConditionId` | **必填** | `condition` 表的 `condition_id`，必须属于该几何 |
| `-ModelRunId` | 取 `geometry_state.model_path` | 指定用哪一次过审的建模运行 |
| `-MeshRunId` | 自动生成 | 指定 run-id；库里已用过或目录已存在都会报错 |
| `-Database` | `workspace.json` 的 `database` | 库路径（与 `db.py` 同一优先级） |
| `-PlanOnly` | 关 | 只做 1–5 步：查库、模型核对、边界层计算，不复制、不启动 Fluent |
| `-Processors` | 不给则用 `mesh_runner.py` 默认值 | 原样透传 `-n`（Fluent 进程数） |
| `-StartTimeout` / `-Timeout` | 不给则用 `mesh_runner.py` 默认值 | 原样透传等待启动 / 总时限（秒） |
| `-StopAfter` | 不设 | 分段调试：`import` / `sizing` / `surface` / `describe` / `share` / `regions` / `update-regions` / `bl` / `volume` |
| `-ShowGui` / `-KeepFluent` | 关 | 原样透传，便于开界面检查 |
| `-DrawSizeControl` | 不给则用 `mesh_missile.py` 默认值 | `true` / `false` |
| `-KeepStagedModel` | 关 | 保留模型暂存副本（默认跑完就删，与派发器一致） |
| `-Launcher` | `fluent_meshing\run_meshing.cmd` | 只在"不启动 Fluent 的调用链自检"时指向替身脚本 |

**退出码**：`0` = PASSED、`1` = FAILED、`2` = 前置校验 / 启动前失败、`3` = STOPPED
（分段调试主动停止，`run.json.status = STOPPED`，**没有做完整验收**，不能当合格网格用）。

**失败阶段与先看哪里**

| 失败阶段 | 先看哪里 |
| --- | --- |
| 参数不合法 / 数据库中找不到几何 / 工况 / 工况与几何不匹配 | 屏幕输出；`python scripts\db.py export --format cases-csv` 查 id |
| 建模尚未通过审核 / 指定的 model_run_id 没有建模审核记录 | `python scripts\review.py --kind model --run-id <model_run_id>` |
| SpaceClaim 模型不存在 / 不符合验收要求 / SHA256 与审核记录不一致 | `data_lib\runs\high\spaceclaim\<model_run_id>\run.json` |
| 边界层参数计算失败 | `python fluent_meshing\boundary_layer.py --length <L> --mach <Ma> --altitude <h>` |
| 模型复制失败 / 模型暂存目录已存在 / 网格运行目录已存在 | 屏幕输出里的源 / 目标路径；换一个 `-MeshRunId` |
| Fluent 启动失败（退出码 2 / 3） | `fluent_meshing\.python-path`、`run_meshing.cmd` 的入口脚本 |
| 网格生成超时 | `<run 目录>\pipeline.log`、`supervisor.log`；加大 `-Timeout` 或 `-StopAfter` 分段定位 |
| 网格质量检查失败 | `<run 目录>\quality.json`、`quality-native.json`、`validation.trn` |
| 独立 Python 复核失败 | `fluent_meshing\.mesh-inspect-python`、`<run 目录>\mesh-inspection.json` |
| 不分阶段的总线索 | `data_lib\runtime\logs\manual_mesh_<mesh_run_id>.log`（本入口自己的记录） |

**手工运行与自动派发的区别（重要）**

`mesh-one.ps1` 是**手工调试**入口，它**不写任何数据库状态**：不改 `mesh_task.status`、
不写 `mesh_path`、不产生 `review` 行，也**不会入库**——因此 `review.py --kind mesh --run-id`
认不出手工运行（库里没有这一行）。成功的运行目录留在
`data_lib\runs\high\fluent_meshing\<run-id>\`；失败的按既有规则被移到
`feedback\fluent_meshing\<run-id>\`。

要让这次网格进入数据库、被下游取用，必须走派发：`dispatch.py --stage fluent_meshing` 领一条 →
跑 → 置回 `pending` → `review.py --kind mesh --run-id <id> --record` 通过才变 `queued`。
换句话说：`mesh-one.ps1` 只保证"这条命令能把网格画出来并报清结果"，不改变任何状态机规则。

---

## 6. 第 5 步：DATCOM 低保真气动计算

**入口**：`DATCOM\scripts\01_batch_datcom.py`。本步骤**不需要模型与网格**，只需库中存在几何与来流。使用 PATH 中的 `python`（本机 3.13，已安装 pandas / numpy / matplotlib），不依赖 `fluent_meshing\_deps` 或 `.mesh_inspect_deps_313`。

**解释器要求**：算例脚本与它调用的 `missile_spec.py`、`report.py` 直接 `import` pandas / numpy / matplotlib。`multiagents_workbench\.venv` 之类只装了 Web 框架的虚拟环境**不带这三个包**，在里面跑会立刻失败（`ModuleNotFoundError: No module named 'pandas'`），派发器现在会在领取任务**之前**拦下并说明原因，不会消耗重试预算。

### 6.1 执行顺序

脚本**直接读库**（`datcom_task ⋈ geometry ⋈ condition`，只 SELECT，不落中间表），不需要先导出一张 CSV：

```powershell
# 1) 先确认本批内容：几个几何、几个高度、几组马赫 × 攻角（不写盘）
python DATCOM\scripts\01_batch_datcom.py --list
#    当前输出摘要：算例总数 1（即 1 个几何），每个几何为「1 个高度 × 4 个攻角 = 4 个组合」；
#    马赫 0.8、攻角 3/4/5/6 度、高度 0 m，并逐个列出 11 个主尺寸与翼型/头型摘要

# 2) 只生成 for005.dat 与几何核对图，不调用 datcom.exe（验证输入卡片时先执行该步骤）
python DATCOM\scripts\01_batch_datcom.py --dry-run

# 3) 正式运行（当前库 4 行 = 1 个几何 × 1 个高度 × 4 个攻角 → 1 次 datcom.exe 调用）
python DATCOM\scripts\01_batch_datcom.py

# 收窄范围：只算一个几何 / 一个高度 / 指定工况（派发器用的就是最后一种）
python DATCOM\scripts\01_batch_datcom.py --geometry-id g48ee1449b30c
python DATCOM\scripts\01_batch_datcom.py --geometry-id g48ee1449b30c --altitude 0
python DATCOM\scripts\01_batch_datcom.py --geometry-id g48ee1449b30c --condition-id c7629485673f6 c808b07935e6d

# 演示入口：既不读库也不读表，用 DATCOM\scripts\demo_cases.py 中的固定算例
python DATCOM\scripts\01_batch_datcom.py --demo
python DATCOM\scripts\01_batch_datcom.py --demo --mach 2.0 2.2 --alpha 4.0 6.0 --alt 5000
```

**数据来源三选一**：默认读库；`--input <csv>` 改读外部输入表（表头同 `db.py export --format cases-csv` 的导出，相对路径以工作区根为准）；`--demo` 用演示参数。`--from-db` 只是把"读库"写成显式开关，与 `--input` 互斥；`--geometry-id` / `--altitude` / `--condition-id` / `--database` 只在读库时有效。

取数前脚本会比对库内 `meta.schema_version` 与 `scripts/db.py` 的 `SCHEMA_VERSION`，不一致就拒绝运行并提示先执行 `python scripts\db.py init`。

**走派发链路只有一条命令**（自动领批、算、自检、把系数写进 `datcom_task` 并置 `queued`）：

```powershell
python scripts\dispatch.py --stage datcom --once
```

### 6.2 批量规模

**一次 `datcom.exe` 调用 = 一个 `geometry_id` + 一个 `altitude_m`**，一次调用即计算该组的全部 `Ma` × `alpha_deg` 组合。因此：

```
调用次数 = 几何数 × 高度数
```

分组由脚本按输入表自动完成，无需拆分文件或编写循环。

### 6.3 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--from-db` | 默认即如此 | 显式声明读库；与 `--input` 互斥 |
| `--geometry-id <id>` | 全部几何 | 只算这个几何（读库时有效） |
| `--altitude <m>` | 该几何全部高度 | 只算这个高度（读库时有效） |
| `--condition-id <id...>` | 该组全部工况 | 只算这几个工况；派发器用它锁住刚领走的行 |
| `--database <db>` | `workspace.json` 的 `database` | 库文件路径；环境变量 `MISSILE_DB` 可覆盖 |
| `--input <csv>` | 无（默认读库） | 改读外部输入表；与上面的读库参数互斥 |
| `--list` | — | 只打印算例与工况组合后退出，不写盘 |
| `--dry-run` | 关 | 只生成输入卡片到 `data_lib/runs/low/<几何>/`，不调用 `datcom.exe`（会覆盖同名 `_for005.dat`） |
| `--demo` | 关 | 用 `DATCOM\scripts\demo_cases.py` 的固定算例，不读库 |
| `--params <json...>` / `--name <id>` / `--mach` / `--alpha` / `--alt` | 见 `demo_cases.py` | 仅 `--demo` 下有效；`--name` 只能配单个 `--params` |
| `--run-id <id>` | `<geometry_id>__shared__<UTC 时间戳>` | 只在单个算例时允许指定 |
| `--timeout <s>` | 300 | 单算例超时秒数 |

### 6.4 运行前即拦截的错误

- 同一 `geometry_id` 的 11 个主尺寸、翼型（`hex` / `naca`）、头型（`cone` / `ogive`）必须一致——翼型/头型是几何身份的一部分；同一批次内允许混用两种翼型与两种头型。
- 同一 `geometry_id` + `altitude_m` 的来流必须是完整矩形，缺少组合时会列出缺失项。
- 重复的（几何、工况、高度）行会直接报错。
- **每个几何每个高度至少给两组攻角**：仅提供一组时，本机 DATCOM 会额外输出一行 α+1°（实测 α = 3° → 输出 3.00 与 4.00），汇总显示「预期 1 条 / 实际 2 条」，退出码 1。

### 6.5 产物

`data_lib\runs\low\<geometry_id>\` 下：

| 文件 | 内容 |
| --- | --- |
| `<geometry_id>_for005.dat` | 实际输入卡片（可追溯至每一张卡片） |
| `<geometry_id>_for006.dat` | DATCOM 原始输出 |
| `<geometry_id>_for022.dat` | Tecplot ASCII 几何外形（单位英尺） |
| `<geometry_id>_geometry_check.txt` / `.png` | 几何核对图与文本 |
| `<geometry_id>_case_params.json` | 本批实际使用的参数 |
| `<geometry_id>_datcom.log` | 运行日志 |
| `<run_id>\run.json` | 每批一份：`conditions` 段是本批每个工况的 `CL` / `CD` / `CM`，也是 `shape.fin_section` / `shape.nose_shape` 的唯一一手记录；审核与入库都以它为据 |

**气动系数不单独存表**：脚本不再写 `<geometry_id>_aero_coefficients.csv`。经派发器运行这条链路时，`review.py` 按本批 `run.json` 逐条核判据，再由 `db.py record-review` 把每个工况的 `CL` / `CD` / `CM` 写进 `datcom_task`；手工运行只留下证据目录，不推进数据库状态（见 §7 注意事项）。要查系数就查库（§3.3）。

`datcom.exe` 运行时的 `for005/for006/for022` 放在 `data_lib\runs\low\.work\`，运行结束后删除。

**重跑的覆盖规则**：同名归档按几何命名，后一次覆盖前一次；历史 `<run_id>\run.json` 按批次保留，不删除、不修改；库里的系数以最近一次审核通过的行为准。单个算例失败不会中断整批：汇总中标为 `[FAIL]` 并写一份状态为 `FAILED` 的 `run.json`，整批退出码 1。

### 6.6 验收

控制台依次打印几何自检（如 `24/24`）、`for022.dat` 反查、系数互校（CL/CD 与 CN/CA、压心），最后输出「批量运行汇总」。退出码 `0` 表示全部通过，`1` 表示存在失败算例。

### 6.7 机器学习（可选）

库里的低保真系数可以直接拿来训练代理模型，输入可以是**点云**（§4.5 生成的
`data_lib\datasets\point_clouds\<geometry_id>\`）或库里的 11 个尺寸 + 来流。全部细节
（环境、预处理口径、三个模型、指标与已知限制）见 **`ML_training\README.md`**。

```powershell
# 1) 点云预处理自检（点云 vs 库参数、部件标签覆盖、采样缓存）
conda run -n aero-ml python ML_training\scripts\pc_dataset.py --check

# 2) 三个模型，交叉验证默认按几何分组（留一几何：测试折是没见过的新外形）
conda run -n aero-ml python ML_training\scripts\02_gpr_baseline.py         # 结构化特征 + GPR
conda run -n aero-ml python ML_training\scripts\04_descriptor_gpr.py       # 点云描述子 + GPR
conda run -n aero-ml python ML_training\scripts\03_pointnet_regression.py  # PointNet（需 torch）
```

当前 844 个算例 / 29 个几何下，留一几何口径的 R²（CL/CD/CM）：结构化特征 + GPR
0.964 / 0.953 / 0.959，点云描述子 + GPR 0.861 / 0.788 / 0.503，PointNet 0.840 / 0.784 / 0.807。
按行随机分折会把点云模型抬到 0.96～0.999，那是同一外形的点云同时出现在训练与测试造成的
泄露，不能当成绩。

---

## 7. 全流程串联：从修改输入表到取得系数

将上述步骤串联执行，通常只需修改 `$g`（几何）与 `$cid`（工况）：

```powershell
# ===== 0) 前提：本次运行的几何 / 工况 =====
$g   = "g48ee1449b30c"      # 目标几何（可用 §3.3.1 查询）
$cid = ""                   # 留空表示使用该几何的第一个工况；也可填入 §3.3.1 查到的 condition_id

# ===== 1) 入库（仅在修改输入表后需要执行；幂等，可重复执行）=====
python scripts\db.py import --table low --dry-run
python scripts\db.py import --table low

# ===== 2) 导出 + 取本行参数 =====
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd'T'HHmmss'Z'")
$csv   = "data_lib\runtime\batch_inputs\all_cases.csv"
python scripts\db.py export --format cases-csv --out $csv | Out-Null
$rows = Import-Csv $csv | Where-Object { $_.geometry_id -eq $g }
if (-not $rows) { throw "库中不存在几何 $g：请先确认输入表已 import，再用 §3.3.1 查询 id" }
$r    = $rows | Select-Object -First 1
$fin  = @{ hex = "hexagon"; naca = "naca" }[$r.fin_section_type]
if (-not $cid) { $cid = $r.condition_id }
"几何 $g 的第一个工况 = $cid（$($r.label)，Ma $($r.Ma)，α $($r.alpha_deg)°，h $($r.altitude_m) m）"

# ===== 3) 建模 =====
$modelRunId = "${g}__shared__$stamp"
$modelArgs = @("spaceclaim\scripts\missile.mjs",
  "--out","data_lib\runs\high\spaceclaim","--run-id",$modelRunId,
  "--name","${g}_spaceclaim.scdoc",
  "--L_N",$r.L_N,"--L",$r.L,"--D",$r.D,"--L_W",$r.L_W,"--C_RW",$r.C_RW,"--C_TW",$r.C_TW,
  "--B_W",$r.B_W,"--L_F",$r.L_F,"--C_RF",$r.C_RF,"--C_TF",$r.C_TF,"--B_F",$r.B_F,
  "--fin_section",$fin,"--thickness_percent",$r.thickness_percent,"--nose_shape",$r.nose_shape)
if ($r.fin_section_type -eq "hex") { $modelArgs += @("--flat_percent",$r.flat_percent) }
else { $modelArgs += @("--le_radius_index",$r.le_radius_index,"--max_thickness_tenths",$r.max_thickness_tenths) }
node @modelArgs
if ($LASTEXITCODE -ne 0) { throw "建模失败，请查看 data_lib\runs\high\spaceclaim\$modelRunId\run.json" }

# ===== 4) 网格生成 =====
$blJson = python -c "import sys,json;sys.path.insert(0,'fluent_meshing');sys.path.insert(0,'scripts');import db,boundary_layer as bl;conn=db.connect(db.resolve_database(None));print(json.dumps(bl.design_for_condition(conn,sys.argv[1],sys.argv[2]).as_dict()))" $g $cid
$bl     = $blJson | ConvertFrom-Json
$meshRunId = "${g}__${cid}__$stamp"
$staged    = "data_lib\runtime\model_stage\$meshRunId\missile.scdoc"
New-Item -ItemType Directory -Force (Split-Path $staged) | Out-Null
Copy-Item "data_lib\runs\high\spaceclaim\$modelRunId\${g}_spaceclaim.scdoc" $staged
cmd /c fluent_meshing\run_meshing.cmd `
  --geometry $staged --run-id $meshRunId `
  --out "data_lib\runs\high\fluent_meshing\$meshRunId\${g}_mesh.msh.h5" `
  --condition-id $cid --first-height $bl.first_height_mm --layers $bl.n_layers `
  --growth-rate $bl.growth_rate --y-plus-target $bl.y_plus_target
if ($LASTEXITCODE -ne 0) { throw "网格失败，请查看 data_lib\runs\high\fluent_meshing\$meshRunId\supervisor.log" }

# ===== 5) DATCOM（与建模/网格无关，可单独跑；这里只算本几何）=====
python DATCOM\scripts\01_batch_datcom.py --geometry-id $g --list
python DATCOM\scripts\01_batch_datcom.py --geometry-id $g
if ($LASTEXITCODE -ne 0) { throw "DATCOM 存在失败算例，请查看 data_lib\runs\low\$g\${g}_datcom.log" }

"全流程完成：模型 $modelRunId / 网格 $meshRunId / 系数已写入 datcom_task（用 §3.3.1 查询）"
```

注意事项：

- 建模与网格**不共用 run-id**（前者为几何级 `shared`，后者为工况级），此为约定，不应强行对齐。
- 手工运行**不推进数据库状态**：状态推进仅由 `scripts\dispatch.py` 完成，写库只有 `scripts\db.py` 一个入口。手工运行生成的目录是证据，不构成入库结果。
- 目录与文件均为**独占创建**：`--run-dir`、`--out`、运行目录三者只要已存在即失败。重跑请更换新的时间戳（上面的 `$stamp` 每次都会变化）。
- 失败时先检查目录内的日志：建模查看 `run.json` / `diagnostic.txt`，网格查看 `supervisor.log` / `pipeline.log`，DATCOM 查看 `_datcom.log`。经派发器运行时，失败目录会被移至 `feedback\<stage>\<run-id>\`；手工运行不会被移动。

### 7.5 自动化链路的关键指令

上面是"自己跑一遍"的手工链。要让库自己排队、执行、审核、入库，用下面这组命令——状态只由 `watch.py`（排队）/ `dispatch.py`（执行）/ `review.py`（判定）推进，写库仍只经 `db.py`。

```powershell
# ---- 派发：领一条、跑、审核、入库 ----
python scripts\dispatch.py --stage datcom --once          # 低保真：领一批（同一几何 + 同一高度）算完并写回 datcom_task
python scripts\dispatch.py --stage spaceclaim --once      # 建模
python scripts\dispatch.py --stage fluent_meshing --once  # 网格（按工况）
python scripts\dispatch.py --stage datcom                 # 不加 --once = 循环跑，空闲时等 --interval 秒（默认 30）
python scripts\dispatch.py --stage datcom --interval 5    # 缩短空转间隔
python scripts\dispatch.py --stage fluent_meshing --spawn # 领一条后立刻起独立子进程返回（watch.py 用的模式）
python scripts\dispatch.py --stage datcom --once --database data_lib\datasets\SQLite\missile.db
python scripts\dispatch.py --stage datcom --once --ignore-control   # 忽略 control 的 paused/stopped，仅供单次调试

# ---- 推进器：补建任务行、拉起网格子进程、僵死回收、修理超时上报 ----
python scripts\watch.py --once
python scripts\watch.py --interval 30
python scripts\watch.py --once --no-dispatch    # 只巡检，不真起 Fluent

# ---- 启停开关：写 control 表，dispatch / watch 都认；优先级 task > stage > workflow ----
python scripts\control.py status
python scripts\control.py pause --target workflow:high --reason "换网格参数"
python scripts\control.py start --target workflow:high
python scripts\control.py stop  --target stage:fluent_meshing --reason "收工"

# ---- 审核：先只看判据，确认后加 --record 才入库 ----
python scripts\review.py --kind datcom --run-id <run_id>
python scripts\review.py --kind datcom --run-id <run_id> --record
python scripts\review.py --kind mesh   --run-id <run_id> --record
```

- `--stage` 只接受 `spaceclaim` / `fluent_meshing` / `fluent_solution` / `datcom`。`fluent_solution` 尚未实现：派发器明确拒绝启动并写一条 `open` 上报单，不假装成功。
- **单工况手工调试**不进这条链路：用 `.\scripts\mesh-one.ps1 -GeometryId <g> -ConditionId <c>`（§5.6）。它不写库、不入库，跑完只给结论与日志位置；要入库仍然走上面的 `dispatch` + `review`。
- `dispatch.py` 跑完把行置回 `pending` 等审核；`datcom` 是特例——它没有 LLM 审核子智能体，跑完立刻调 `review.py --kind datcom --record` 自检入库，通过即 `queued`（已完成）。
- 审核被拒会置 `repairing` 并重试；累计被拒超过自修预算（`SELF_REPAIR_BUDGET` = 2）才置 `blocked`（未完成）并写上报单，人工处理完用 `python scripts\db.py requeue --stage datcom --geometry-id <id> --condition-id <cid> --resolve-reports` 放回队列。
- `datcom` 的子进程用**当前解释器**跑，需要 pandas / numpy / matplotlib；缺包时派发器在领取任务**之前**就退出（退出码 2），不消耗重试预算（见 §6 的解释器要求）。
- 看结果：`python scripts\db.py check`（46 项自检）、§3.3.1 的导出表，或直接查任务表。

---

## 8. 第 6 步：Fluent Solution 求解（尚未实现）

`fluent_solution\` 目录为空，编写脚本时需遵守的接口已确定：

| 接口 | 位置 / 形状 |
| --- | --- |
| 上游交接 | 查 `mesh_task`：`status='queued'` 且 `mesh_path` 非空，取该行 `run_id` / `mesh_path`；同 `run_id` 的 `review` 行给出 `verdict='passed'` 与 `artifact_sha256`，用于复核产物。原先的 `data_lib\queues\` 指针目录已移除，不再经文件交接 |
| 网格文件 | `mesh_task.mesh_path`（相对工作区），目前指 `data_lib/runs/high/fluent_meshing/<run_id>/<geometry_id>_mesh.msh.h5` |
| 工况 | 库表 `condition(mach, alpha_deg, altitude_m)`，`run_id` 中段就是 `condition_id` |
| 产物目录 | `data_lib/runs/high/fluent_solution/<run_id>/`，含 `run.json`（`status` + `verification.runtimeVerified`）与 `result.json` |
| 结果 | 只能经审核入库，写进 `cfd_task` 的 `CL` / `CD` / `CM` / `converged` / `residual` |
| 审核 | `python scripts/review.py --kind solution --run-id <run_id>`（库里必须已有该 `run_id`） |

在脚本补齐之前，求解只能在 Fluent 中手工完成：打开 `fluent_meshing` 产物中的网格，按数据库中的 `condition` 设置边界条件。

---

## 9. 验收与产物速查

| 阶段 | 退出码 0 的判据 | 第一检查点 |
| --- | --- | --- |
| 入库 | `新增…/已存在跳过…` 打印完成且未出现「有错行」 | `python scripts\db.py check` |
| 建模 | 逐条判据全 `通过`，`run.json.status` = `PASSED` | `runs\high\spaceclaim\<run-id>\run.json` |
| 点云 | 24 项几何自检全 `PASS`；批量汇总结尾「失败 0」 | `datasets\point_clouds\<geometry_id>\<geometry_id>_pointcloud_meta.json` 的 `checks` |
| 网格 | stdout 最后一行 `status` 为 `PASSED`（两道独立检查） | `runs\high\fluent_meshing\<run-id>\supervisor.log` |
| DATCOM | 「批量运行汇总」无 `[FAIL]` | `runs\low\<geometry_id>\<geometry_id>_datcom.log` |

进程退出码本身不能作为几何或网格正确的证明，应仅依据脚本打印的逐条判据判断。

---

## 10. 常见故障

| 现象 | 原因 / 处理 |
| --- | --- |
| 任何脚本报 `'gbk' codec can't encode character ...` | 控制台为 cp936，某行输出含 GBK 无法编码的字符。先设置 `$env:PYTHONUTF8=1` 后重跑；若由脚本自身输出引起，属于缺陷，需要修复脚本 |
| 中文输出乱码 `�����Ŀ¼` | 脚本按 UTF-8 输出、控制台按 GBK 解码，执行 `chcp 65001` 后重跑（产物文件不受影响） |
| 建模报 `SpaceClaim.exe not found` | 未执行 `npm run setup`，也未设置 `SCDM_EXECUTABLE` / `AWP_ROOT<版本>` |
| 网格报 `Unknown exception` 出现在 sizing | 模型文件名主干不是 `missile`（见 §5.2） |
| 网格判 `FAILED`：`isolated mesh-inspection interpreter is not configured` | `fluent_meshing\.mesh-inspect-python` 未写入或路径失效 |
| 网格报 `no python 3.10/3.11 interpreter found` | PyFluent 仅支持 3.10/3.11；请写入 `fluent_meshing\.python-path` 或设置 `FLUENT_MESH_PYTHON` |
| `运行目录已存在` / `--out 指向的文件已存在` | 独占创建。请更换新的 `--run-id`，或确认未被占用后删除该空目录 |
| `目录无法删除` | `.\scripts\find-directory-owner.ps1 -Path <目录>` 查明占用该目录的进程 |
| DATCOM 报 `ModuleNotFoundError: No module named 'pandas'` | 用错了解释器：DATCOM 需要 pandas / numpy / matplotlib。退出当前虚拟环境，用 PATH 里的 3.13 重跑（见 §6 的解释器要求） |
| DATCOM 报「找不到输入表」 | 给了 `--input` 但路径不对（默认读库，不给 `--input` 就不会读表） |
| DATCOM 报 `schema_version … 不一致` | 库文件是旧结构，先执行 `python scripts\db.py init` 完成迁移 |
| DATCOM 汇总里「预期 1 条 / 实际 2 条」 | 每个几何每个高度仅提供了一个攻角，需补充至两个及以上 |
| `import` 报「第 N 行：…」整份未写入 | 修改输入表；`import` 中只要有一行不合规则整份不写 |
| `运行 scripts is disabled on this system` | 用 `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run.ps1 <mode> ...`，或直接使用本文中的原始命令 |
| `mesh-one.ps1` 报「模型 SHA256 与审核记录不一致」 | 模型在审核之后被重新保存过（界面保存 / 读取器写回缓存都会改字节）。重跑建模并重新审核，再用新模型画网格；不要绕过这条检查 |
| `mesh-one.ps1` 报「模型暂存目录已存在」 | 同一个 `-MeshRunId` 的上一次暂存副本还在。换一个 run-id；确认无用后可删 `data_lib\runtime\model_stage\<run-id>\`，或加 `-KeepStagedModel` 保留以便排查 |
| `mesh-one.ps1` 结论是 `STOPPED`（退出码 3） | 用了 `-StopAfter`，是分段调试，没做完整验收；去掉该参数重跑才是完整链路 |
| 自己手写 `cmd /c <路径含空格的启动器> …` 报「不是内部或外部命令」 | `cmd /c` 后面第一个 token 带引号时，cmd 会删掉整行首尾引号。用 `cmd /c call "<启动器>" …`（`mesh-one.ps1` 就是这么调的），或把工作区放在不含空格的路径下 |

---

## 附录 A：库表与状态词（用于理解日志）

状态词分两套，库中存储英文码：

| 代码 | 中文 | 含义 | 适用 |
| --- | --- | --- | --- |
| `pending` | 待处理 | 已入库 / 刚建行 / 脚本已完成**待审核** | 四张表 |
| `repairing` | 修理中 | 审核不通过，或进程非正常消失 | 四张表 |
| `queued` | 已完成 | **审核通过**，可被下一流程取用；`review.verdict = passed` 写到的就是它 | 四张表 |
| `blocked` | 未完成 | 自修预算（`SELF_REPAIR_BUDGET` = 2 次）耗尽仍不过：自动流程停手，等人工处理 | 仅三张任务表 |

状态记录在四张表上，粒度不同：

| 阶段 | 状态字段 | 粒度 | 是否接受 `blocked` |
| --- | --- | --- | --- |
| SpaceClaim | `geometry_state.model_status` | 按几何 | 否（建模保持三态） |
| Fluent Meshing | `mesh_task.status` | 按 `(geometry_id, condition_id)` | 是 |
| Fluent Solution | `cfd_task.status` | 按 `(geometry_id, condition_id)` | 是 |
| DATCOM | `datcom_task.status` | 按 `(geometry_id, condition_id)`，执行时按"几何 + 高度"合批 | 是 |

`blocked` 只有一处写入：审核被拒且该任务的累计被拒次数超过自修预算时由 `record_review` 写入，同一次写入还会生成一条 `open` 上报单；人工处理后可执行 `python scripts\db.py requeue ... --resolve-reports` 放回 `pending`。建模表保持三态，其失败仍停在 `repairing` 并靠上报单提请人工。

12 张表：`meta` `geometry` `geometry_state` `condition` `mesh_task` `cfd_task` `datcom_task` `review` `report` `training_round` `task_process` `control`。

手工运行时不需要关心状态机；如需走审核与派发，入口是附录 B 里的 `watch.py` / `dispatch.py` / `review.py` / `control.py`，规则以 `scripts\db.py`（`MODEL_STATUSES` / `TASK_STATUSES` / `CLAIM_GATES` / `SELF_REPAIR_BUDGET` / `record_review`）为准。

## 附录 B：`scripts\` 各脚本职责

三条分工原则：**状态仅由 `watch.py`（排队）/ `dispatch.py`（执行）/ `review.py`（判定）推进**；**写库只有 `scripts\db.py` 一个入口**；**路径全部相对解析**（由 `__file__` / `$PSScriptRoot` 推导工作区根，再读取 `workspace.json`）。

| 文件 | 作用 | 常用调用 |
| --- | --- | --- |
| `db.py` | **唯一写库入口**。建表与自检、16 参数规范化与哈希身份、`import` / `export`、原子领取、记审核、上报单、重排、启停表、`gc` | `python scripts\db.py check`、`python scripts\db.py import --table low` |
| `watch.py` | 唯一推进器。只认 `queued`，把它推到下一个流程；建模过审后为每个工况新建 `pending` 的 `mesh_task` 行、启动网格子进程、僵死回收、恢复被 `gc` 删除过产物的行，并在输出里提示 `blocked`（未完成）的行 | `python scripts\watch.py --once`（全部指令见 §7.5） |
| `dispatch.py` | 执行器。原子领取一条 `pending`、拼装命令行、启动子进程、超时终止整棵进程树、成功后置回 `pending`；`datcom` 阶段跑完立即自检入库 | `python scripts\dispatch.py --stage datcom --once`（全部指令见 §7.5） |
| `control.py` | 启停开关（`start` / `pause` / `stop` / `status`），`stop` 确认进程已终止后才修改状态 | `python scripts\control.py status` |
| `review.py` | 审核判据，四个 `kind`（`model` / `mesh` / `solution` / `datcom`）各一套确定性检查；加 `--record` 才写入数据库 | `python scripts\review.py --kind mesh --run-id <run_id> --record` |
| `train.py` | 训练一轮并提取补点（当前为 k-NN 占位实现） | `python scripts\train.py --dry-run` |
| `run.ps1` | 薄转发壳，13 个 mode：`spaceclaim` / `fluent_meshing` / `verify-spaceclaim` / `verify-meshing` / `spaceclaim-mcp` / `index` / `db` / `watch` / `control` / `dispatch` / `review` / `train` / `docs` | `.\scripts\run.ps1 spaceclaim --list` |
| `mesh-one.ps1` | **单工况手工网格入口**（§5.6）：查库核对 → 定位并校验模型 → 调 `boundary_layer.py` → 暂存复制 → `cmd /c` 启动 `run_meshing.cmd` → 读 `run.json` 判 `PASSED`/`FAILED`/`STOPPED` → 打印汇总与日志。**不写库、不入库** | `.\scripts\mesh-one.ps1 -GeometryId <g> -ConditionId <c>`、`-PlanOnly` |
| `mesh_plan.py` | `mesh-one.ps1` 的第 1 步（只读）：核对几何 / 工况 / 模型与 SHA256、按工况算边界层、给出 run-id 与全部路径；输出一行 ASCII JSON，不建目录、不写文件、不启动 Fluent | `python scripts\mesh_plan.py --geometry-id <g> --condition-id <c>` |
| `docs.py` | 将参数默认值同步进 README 的 `<!-- AUTO-PARAMS -->` 生成块；块外正文不改动 | `python scripts\docs.py --check` |
| `snapshot.ps1` / `rollback.ps1` / `migrate.ps1` / `retire-old.ps1` | 备份 / 回滚 / 早期一次性迁移 / 退役旧工作流 | 低频操作，执行前先查看 `--help` 与前置条件 |
| `find-directory-owner.ps1` | 查询占用目录的进程 | `.\scripts\find-directory-owner.ps1 -Path <目录>` |
| `compare-models.mjs` | 对比两次建模运行的 `run.json` / `params.json` / `result.json` | `node scripts\compare-models.mjs <基线目录> <对比目录>` |

任一 Python 脚本加 `--help` 即可查看完整参数表；本文只做索引，参数以脚本为准。
