# ML_training — 低保真气动代理模型

**只做低保真（DATCOM）数据的机器学习实验**。高保真链路（SpaceClaim 建模 → Fluent
Meshing → Fluent 求解）不在本目录的职责范围内，运行期也已按要求停用：库里
`control` 表的 `workflow:high` 被置为 `stopped`，`feedback/`、`data_lib/runs/high/`、
`data_lib/runtime/` 的历史产物已清空。要恢复高保真链路，先把那个开关改回 `running`。

## 1. 环境

专用 conda 环境 `aero-ml`（Python 3.11 + numpy / scipy / pandas / scikit-learn /
matplotlib / joblib），装法见 `environment.yml` 的头部注释。

**这个环境必须用 OpenBLAS 版的 BLAS/LAPACK，不能用默认的 MKL**：本机实测 MKL 组合下
`np.linalg.cholesky` 一调用就把进程打崩（`Windows fatal exception 0xc06d007f`，
连 `cholesky(np.eye(200))` 都过不去，`KMP_DUPLICATE_LIB_OK` 和限线程都救不回来），
换成 OpenBLAS 后 400×400 的 Cholesky 与 GPR 拟合全部正常。`environment.yml` 里已经把
`libblas` / `liblapack` 钉到 openblas 变体；若你重建环境时漏了这两行，GPR 会在
`scipy.linalg.cholesky` 处静默崩掉（没有任何 traceback，只有一个非零退出码）。

为什么单独建第三个环境：AGENTS.md 规定 `_deps`（PyFluent，CPython 3.10）与
`.mesh_inspect_deps_313`（网格检查，CPython 3.13）互不相容、不得混用；ML 是第三件事，
就独立成第三个环境。它装在 conda 的 envs 目录（仓库之外），不污染 Git。

跑法三选一（**不要**把 `aero-ml` 设成 VSCode 的工作区解释器——那会顶掉 DATCOM 链子
要用的系统 3.13）：

```powershell
conda run -n aero-ml python ML_training\scripts\02_gpr_baseline.py
& "D:\Program Files\anaconda3\envs\aero-ml\python.exe" ML_training\scripts\02_gpr_baseline.py
conda activate aero-ml; python ML_training\scripts\02_gpr_baseline.py
```

直接调环境里的 python.exe 时建议先设 `$env:MPLCONFIGDIR` 到
`ML_training\artifacts\.cache\matplotlib`，让 matplotlib 的字体缓存落在工作区内。

## 2. 设计空间（照抄给定文献表 2）

对 8 个舵面尺寸做拉丁超立方采样，其余尺寸取表 2 的基准值固定：

- 采样（区间即表 2 的下限 / 上限，单位 m）：`L_W`、`C_RW`、`C_TW`、`B_W`、
  `L_F`、`C_RF`、`C_TF`、`B_F`
- 固定：`L_N`、`L`、`D`（表 2 没有给出区间）
- 固定：舵面翼型段三参数与头型（表 2 未列，取库内现有几何的那一套：hex + cone）

注意 `B_W` 的上限小于它的基准值（表 2 原样），不要"修正"成基准值。

来流条件同样照抄：马赫数 2.00 / 2.04 / 2.08 / 2.12 / 2.16 / 2.20，攻角 4.0° / 4.5° /
5.0° / 5.5° / 6.0°，每个几何 30 个工况；飞行高度第一轮固定 0 m（每多一个高度值就多一次
DATCOM 调用）。

数值的唯一来源是两个脚本前部的配置区：`scripts/01_design_lhs.py`（范围、固定量、
工况网格、样本量、随机种子）与 `scripts/02_gpr_baseline.py`（特征、核、交叉验证折数）。
本文不再抄写一遍，免得和代码打架。

## 3. 两个脚本

### `scripts/01_design_lhs.py` — 生成待算设计表

拉丁超立方采样 → 23 列输入表（与 `data_lib/inputs/low_fidelity.csv` 同构，
utf-8-sig + CRLF）。每一行都先送进 `scripts/db.py` 的 `identify_geometry` 预演一遍
"导入时会发生什么"：几何不自洽的行丢掉，会被静默钳位（梢弦 < 1 mm 抬到 1 mm）的行也
丢掉——否则两个不同的设计点会塌成同一个 `geometry_id`。**不连库、不调 DATCOM。**

产物：`artifacts/design/lhs_<tag>.csv`（默认 `lhs_v2.csv`）。

### `scripts/02_gpr_baseline.py` — 高斯过程回归基线

以 `mode=ro` 只读打开库，取 `datcom_task ⋈ geometry ⋈ condition` 里 CL / CD / CM 三项
都有值的行。CL / CD / CM 各建一个独立的高斯过程（三项量级差一个数量级，共用多输出核
会互相拖累）。输入标准化、长度类参数先取 log10；核是
`ConstantKernel × Matern(nu=2.5, ARD) + WhiteKernel`。默认口径是**超参在全量数据上优化
一次、10 折交叉验证复用**（`--refit-hyper` 改成逐折重新优化，慢约一个数量级），
同时给 Ridge 与随机森林两个对照。

产物（`artifacts/gpr/<run_id>/`）：`metrics.json`（指标、超参、长度尺度、数据指纹、
运行配置）、`parity_<目标>.png`、`sigma_<目标>.png`、`model_<目标>.joblib`。

## 4. 标准流程

```powershell
# 1) 生成设计表（不碰库）
python ML_training\scripts\01_design_lhs.py

# 2) 入库前三道闸
python scripts\db.py import --table low --file ML_training\artifacts\design\lhs_v2.csv --dry-run
Copy-Item data_lib\datasets\SQLite\missile.db $env:TEMP\probe.db
python scripts\db.py --database $env:TEMP\probe.db import --table low --file ML_training\artifacts\design\lhs_v2.csv
python scripts\db.py --database $env:TEMP\probe.db check

# 3) 正式入库
python scripts\db.py import --table low --file ML_training\artifacts\design\lhs_v2.csv

# 4) 跑 DATCOM（--once 一次只处理一个几何，循环到队列空）
python scripts\dispatch.py --stage datcom --once

# 5) 回归
conda run -n aero-ml python ML_training\scripts\02_gpr_baseline.py
```

`--database` 是 `db.py` 的**全局**参数，必须写在子命令前面；`dispatch.py`、
`01_batch_datcom.py` 各自的 `--database` 则是各自子命令的参数，位置不同，别照抄。

## 5. 已知限制（读之前先看这条）

**DATCOM 会在"一次调用里跨多个马赫数"时直接崩溃。** 实测症状是

```
run-time error M6201: MATH
- sqrt: DOMAIN error
CONERR - INPUT ERROR CHECKING
```

此时几何自检 24/24 全过、`for022` 外形反查 19/19 全过，输入卡片也没有语法错误——崩溃
发生在气动计算内部，是 DATCOM 自身的数值缺陷，不是我们的卡片写错。

定位过程（同一个几何，`g14feb65e40ed`）：

- 单个工况点（Ma 2.00 / α 4.0°）→ 正常；
- 固定一个马赫数、跑全部 5 个攻角 → 正常；
- 一次调用里放 3 个马赫 × 5 个攻角 → 崩；
- 一次调用里放 6 个马赫 × 1 个攻角 → 崩。

**结论：病灶在"跨马赫数插值"，与攻角无关；把马赫拆成一次一个就能算。** 删掉
`DAMP` / `DERIV` 卡片没有任何改善，所以也不是动态导数那一段。

这个缺陷对产出的影响不小：按表 2 的区间采 50 个几何、每次调用带 6 个马赫，**崩了 19 个
（38%）**，只有 31 个算完。早期 ±20% 的网格（4 个马赫）崩 5%～10%，Ma = 0.6 尤其脆弱
（80 个几何里崩 4 个；同一个几何换成 0.5999 或 0.6001 就正常）。马赫越密、越靠近
DATCOM 内部表格节点，越容易踩到。

**派发器没有"放弃"机制**：`_claim_rows` 只按 `geometry_id` 排序、`claimed_at IS NULL`
过滤，`attempts` 不参与筛选；失败后任务被置回 `pending` 并累加 `attempts`，于是排在最
前面的坏几何会被永远重复领取，队列直接堵死。批量运行时必须人工把算不出来的那几个几何
的 `datcom_task` 行清掉（保留 `geometry` 与 `report` 作为"这条算不出来"的证据），队列
才会继续往下走。

要把这批设计点补齐，唯一的办法是让 `DATCOM/scripts/01_batch_datcom.py` 按
"(几何, 高度, 马赫数)" 而不是 "(几何, 高度)" 分批调用——那属于改抓取/生成逻辑，不在
本目录权限内，需要单独确认。

其余限制：飞行高度固定 0 m；`datcom_task.log_path` 在低保真链路上仍为 NULL（历史遗留）；
`origin` 只有 `human` / `active_learning` 两个合法值，设计集的来源记在 `label` 列
（`v2-g007-c03` 这种）。

## 6. 产物与清理

`artifacts/` 整个目录不入库（`.gitignore` 里有 `/ML_training/artifacts/`）：

- `artifacts/design/` 设计表（可随时用同一个 `--seed` 重新生成）
- `artifacts/gpr/<run_id>/` 每次训练一套产物，`<run_id>` 是 UTC 时间戳加 `--tag`
- `artifacts/.cache/` matplotlib 字体缓存

DATCOM 的算例归档仍按主 README 的约定落在 `data_lib/runs/low/<geometry_id>/`。
