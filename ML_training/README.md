# ML_training — 低保真气动代理模型（数据列基线 + 点云输入）

**只做低保真（DATCOM）数据的机器学习实验**。高保真链路（SpaceClaim 建模 → Fluent
Meshing → Fluent 求解）不在本目录的职责范围内，运行期也已按要求停用：库里
`control` 表的 `workflow:high` 被置为 `stopped`，`feedback/`、`data_lib/runs/high/`、
`data_lib/runtime/` 的历史产物已清空。要恢复高保真链路，先把那个开关改回 `running`。

## 1. 环境

专用 conda 环境 `aero-ml`（Python 3.11 + numpy / scipy / pandas / scikit-learn /
matplotlib / joblib + pip 装的 CPU 版 PyTorch），装法见 `environment.yml` 的头部注释。

**这个环境必须用 OpenBLAS 版的 BLAS/LAPACK，不能用默认的 MKL**：本机实测 MKL 组合下
`np.linalg.cholesky` 一调用就把进程打崩（`Windows fatal exception 0xc06d007f`，
连 `cholesky(np.eye(200))` 都过不去，`KMP_DUPLICATE_LIB_OK` 和限线程都救不回来），
换成 OpenBLAS 后 400×400 的 Cholesky 与 GPR 拟合全部正常。`environment.yml` 里已经把
`libblas` / `liblapack` 钉到 openblas 变体；若你重建环境时漏了这两行，GPR 会在
`scipy.linalg.cholesky` 处静默崩掉（没有任何 traceback，只有一个非零退出码）。

PyTorch 只给 `03_pointnet_regression.py` 用，**CPU 版即可**：

```powershell
& "D:\Program Files\anaconda3\envs\aero-ml\python.exe" -m pip install --index-url https://download.pytorch.org/whl/cpu torch
```

没装 torch 时 `01` / `02` / `pc_dataset` / `04` 照常可用（只用 numpy / scipy / sklearn）。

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

### 2.1 表 2 之外的一条约束：梢弦必须短于根弦

舵面侧视是"后缘垂直于弹轴"的直角梯形，前缘后掠量由弦长派生（点云脚本里
`sweep_le ≡ c_root - c_tip`）。于是两对弦长并不独立：`C_TF > C_RF` 会变成**前掠前缘**，
而点云脚本的 24 项自检硬性要求 `c_root > c_tip`、SpaceClaim 也会为此告警。表 2 只给了
两个独立的区间（`C_RF` 0.10–0.40、`C_TF` 0–0.25，后者上限比前者下限还大），所以第一版
有 **9 / 50** 个几何是"DATCOM 算得出来、点云建不出来"的。

现在 `01_design_lhs.py` 在采样阶段就把这类点排除（`CHORD_PAIRS`）。前舵本来就不可能
违反（`C_TW` 上限 0.09 < `C_RW` 下限 0.10），只有后舵需要筛；不筛的话约 18% 的候选
会被点云脚本判为不合格。

### 2.2 当前库里的数据规模

| 项 | 数量 | 说明 |
| --- | --- | --- |
| `geometry` | 51 | 41 个有效设计点 + 9 个加约束后补采的设计点 + 1 个历史几何 |
| 有点云的几何 | 51 | `python DATCOM\scripts\05_batch_pointcloud.py --all`，24 项自检全过 |
| 有系数的算例 | 844 | 29 个几何 × 约 30 个工况；其余几何被 DATCOM 的崩溃吃掉（见 §6） |
| 工况（`condition`） | 34 | 设计集的 30 个 + 历史遗留 4 个 |

## 3. 五个脚本

### `scripts/01_design_lhs.py` — 生成待算设计表

拉丁超立方采样 → 23 列输入表（与 `data_lib/inputs/low_fidelity.csv` 同构，
utf-8-sig + CRLF）。每一行都先送进 `scripts/db.py` 的 `identify_geometry` 预演一遍
"导入时会发生什么"：几何不自洽的行丢掉，会被静默钳位（梢弦 < 1 mm 抬到 1 mm）的行也
丢掉，梢弦不短于根弦的行同样丢掉（§2.1）。**不连库、不调 DATCOM。**

产物：`artifacts/design/lhs_<tag>.csv`（默认 `lhs_v2.csv`；补采那 9 个点用的是
`lhs_v3.csv`）。

### `scripts/02_gpr_baseline.py` — 结构化特征的高斯过程基线

以 `mode=ro` 只读打开库，取 `datcom_task ⋈ geometry ⋈ condition` 里 CL / CD / CM 三项
都有值的行。输入是**库里的 11 个主尺寸 + 三个来流参数**（不是点云），CL / CD / CM 各建
一个独立的高斯过程。长度类参数先取 log10，输入与输出都标准化，核是
`ConstantKernel × Matern(nu=2.5, ARD) + WhiteKernel`；同时给 Ridge 与随机森林两个对照。

分折口径由 `--cv` 决定，**默认 `geometry`（留一几何）**：

- `--cv geometry`：每一折留出一只**训练时没见过**的外形（29 折）。这才是代理模型
  真实要回答的问题。
- `--cv row`：按行随机 10 折（旧口径）。同一几何的 30 个工况会同时出现在训练与测试，
  指标偏乐观；保留它是为了量化泄露有多大。

产物（`artifacts/gpr/<run_id>/`）：`metrics.json`（指标、超参、长度尺度、数据指纹、
运行配置）、`parity_<目标>.png`、`sigma_<目标>.png`、`model_<目标>.joblib`。

### `scripts/pc_dataset.py` — 点云预处理（模型输入的那一层）

把 `04_pointnet_demo.py` 写出的点云变成固定形状的张量，供 `03` / `04` 共用。口径：

| 项 | 默认 | 理由 |
| --- | --- | --- |
| 每几何点数 | 2048（PointNet 用 512） | 原始点云 16384 点、已在 CFD 关键部位加密，只做降采样 |
| 采样方式 | `fps`（最远点采样） | 8:1 压缩下比随机采样覆盖更均匀；`--sampler random` 可对照 |
| 随机种子 | 0 | 种子由"几何标识 + 全局种子"派生，逐几何固定、与遍历顺序无关 |
| 归一化 | 坐标 ÷ 名义总长 `L`（3.69 m） | **不做逐云归一化**：逐云缩放会把"这只几何更大"这条信息抹掉 |
| 通道 | `x/L, y/L, z/L` + 部件标签 one-hot（5 类） | 标签是 `04` 免费给的，让模型区分舵面与弹身 |
| 来流 | 不进点云通道 | 形状用共享点 MLP + 最大池化提，来流在头部拼进来，一份点云给 30 个工况共用 |

点数够不够，量一下最直接：**舵面点占全云 16%（512 点时每片舵只有约 21 个点，
2048 点时约 92 个点）**。舵面的弦长、展长、后掠都靠这十几个点定，所以点数
是 PointNet 精度最直接的瓶颈之一——想提升先加 `-n`，再考虑换主干。

三份文件（`*_pointcloud.xyz`、`_labels.txt`、`_meta.json`）都要读：xyz 给坐标、labels
给部件、meta 给 11 个主尺寸（用来核对"这份点云确实是库里那只几何"）。采样结果按
`(几何标识, 点数, 采样方式, 种子, 是否带标签, 源文件大小+修改时间)` 哈希缓存到
`artifacts/pc_cache/`，点云重新生成后自动失效。

`--check` 除了逐几何核对，还能出一张三视图做目视验收（按部件着色，采样太少时舵面
会先被抽空，一眼就能看出来）：

```powershell
conda run -n aero-ml python ML_training\scripts\pc_dataset.py --figure g0a4a16c05cc2 -n 512
```

```powershell
conda run -n aero-ml python ML_training\scripts\pc_dataset.py --check        # 逐几何核对，退出码 0/1
conda run -n aero-ml python ML_training\scripts\pc_dataset.py --check --all-clouds --report ML_training\artifacts\pc_cache\report.json
conda run -n aero-ml python ML_training\scripts\pc_dataset.py --out ML_training\artifacts\pc_cache\all_2048.npz
```

### `scripts/04_descriptor_gpr.py` — 点云描述子 + 高斯过程

不训练网络，先把点云压成一个 **78 维旋转无关描述子**，再喂给与 `02` 同一套 GPR：

- 轴向剖面：沿弹轴分 16 段，每段最大半径 / 平均半径 / 点数占比（3 × 16）；
- 部件矩：每个部件（头锥 / 圆柱 / 尾盖 / 前舵 / 后舵）的点数占比、轴向均值、
  轴向标准差、最大半径（4 × 5）；
- 舵面平面形状：用"圆柱段点的半径就是弹身半径"这一事实，从点云反解每组舵的展长、
  根弦、梢弦、前后缘轴向位置（5 × 2）。

描述子维数（78）远多于几何数（29），直接上 ARD 核会过参数化、梯度张量也吃内存，所以
按折内 PCA 降到 12 维再拼上两个来流条件。核超参**每折在训练折的一个子样本上重新优化**
（`--hyper-rows`，默认 240 行）。这一条很关键：若沿用"全量优化一次、各折复用"，全量的
长度尺度是在"同一几何既在训练又在测试"的条件下选出来的，几何维度会被拉长到几乎无效，
留一时 R² 直接掉到 0 附近。

### `scripts/03_pointnet_regression.py` — PointNet 端到端回归

逐点共享 MLP（`8 → 32 → 64 → 128`，BatchNorm + ReLU）→ 在点数维取最大值 →
拼上标准化的 `(mach, alpha_deg)` → `130 → 128 → 64 → 3`。36,387 个参数。

刻意的省略（不是遗漏）：没有 T-Net（点云本来就是规范坐标系：弹轴 = +X、弹尖在原点、
十字舵 90°），没有法向，不输出不确定度（要确定度用 `04`）。训练用 Adam + 余弦退火、
固定 80 轮、不设验证集早停——留一几何时验证集只有 1 个外形（30 行），拿它早停噪声太大：
实测最好轮次几乎总落在第 19～20 轮，模型严重欠拟合，CL 的 R² 反而是负的。要恢复早停用
`--val-geometries 1`。

## 4. 标准流程

```powershell
# 1) 生成设计表（不碰库）
python ML_training\scripts\01_design_lhs.py

# 2) 入库前三道闸
python scripts\db.py import --table low --file ML_training\artifacts\design\lhs_v2.csv --dry-run
Copy-Item data_lib\datasets\SQLite\missile.db $env:TEMP\probe.db
python scripts\db.py --database $env:TEMP\probe.db import --table low --file ML_training\artifacts\design\lhs_v2.csv
python scripts\db.py --database $env:TEMP\probe.db check

# 3) 正式入库 → 跑 DATCOM（--once 一次一个几何，循环到队列空）
python scripts\db.py import --table low --file ML_training\artifacts\design\lhs_v2.csv
python scripts\dispatch.py --stage datcom --once

# 4) 点云（全部几何，一个几何一个目录）
python DATCOM\scripts\05_batch_pointcloud.py --all

# 5) 点云预处理自检 → 建模
conda run -n aero-ml python ML_training\scripts\pc_dataset.py --check --report ML_training\artifacts\pc_cache\report.json
conda run -n aero-ml python ML_training\scripts\02_gpr_baseline.py            # 结构化特征基线
conda run -n aero-ml python ML_training\scripts\04_descriptor_gpr.py          # 点云描述子 + GPR
conda run -n aero-ml python ML_training\scripts\03_pointnet_regression.py     # PointNet（需 torch）
```

`--database` 是 `db.py` 的**全局**参数，必须写在子命令前面；`dispatch.py`、
`01_batch_datcom.py` 各自的 `--database` 则是各自子命令的参数，位置不同，别照抄。

## 5. 结果（844 个算例 / 29 个几何 / 两次分折口径）

R²、RMSE 都是**折外预测**在原单位下的值；`RMSE/std` 是误差相对目标标准差，跨目标可比。

| 模型（输入） | 分折 | CL R² | CD R² | CM R² | 备注 |
| --- | --- | --- | --- | --- | --- |
| 结构化特征 + GPR（11 尺寸 + 来流） | 留一几何 | **0.964** | **0.953** | **0.959** | 目前最好；Ridge 对照 0.90 / 0.79 / 0.81 |
| 点云描述子 + GPR（78 维 → PCA 12） | 留一几何 | 0.861 | 0.788 | 0.503 | 只用了点云，没读库里的尺寸 |
| PointNet（512 点 × 8 通道） | 留一几何 | 0.840 | 0.784 | 0.807 | 端到端，36k 参数 |
| 结构化特征 + GPR | 按行随机 10 折 | 0.993 | 0.996 | 0.994 | 旧口径，偏乐观但只高 3 个点 |
| 点云描述子 + GPR | 按行随机 10 折 | 0.998 | 0.998 | 0.999 | 同一模型、同一数据，只换分折口径 |
| PointNet | 按行随机 10 折 | 0.963 | 0.949 | 0.959 | 同一模型、同一数据，只换分折口径 |

三条结论：

1. **点云能表达气动特性，但当前样本量买不起端到端网络。** PointNet 与描述子 GPR 在
   "没见过新外形"的口径下是 0.78～0.86，结构化特征 + GPR 是 0.95～0.96——差距来自
   信息量与样本效率，不是实现错误（描述子用 29 个几何的均值做 ridge 就有 0.85 / 0.62 / 0.80，
   与 8 个原始尺寸的 0.86 / 0.50 / 0.91 基本持平，说明点云里的信息是够的）。
2. **按行随机分折对点云模型是灾难性泄露**：同一个外形的点云原封不动出现在训练集里，
   描述子 GPR 的 R² 从 0.86/0.79/0.50 虚高到 0.998/0.998/0.999；PointNet 也从
   0.84/0.78/0.81 虚高到 0.96/0.95/0.96。结构化特征只从 0.96 虚高到 0.99，所以以前
   那个 0.99 至少还站得住。
3. **GPR 的不确定度在留一几何下不可信**：95% 区间的实测覆盖率只有 0.48～0.64（结构化
   特征那条好一些，0.88～0.996）。外推到没见过的外形时，GP 的方差给得太小，不能直接
   当误差棒用。

要缩小与结构化特征的差距，优先级是：**加几何数**（29 → 数百）> 增大每云点数
（512 → 2048，PointNet 的时间大致线性涨）> 换更强的主干（DGCNN / 带 T-Net 的 PointNet++）。

## 6. 已知限制（读之前先看这条）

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

这个缺陷对产出的影响很大：按表 2 的区间采 50 个几何、每次调用带 6 个马赫，**崩了 19 个
（38%）**；加弦长约束后补采的 9 个又崩了 5 个（56%）。当前 51 个几何里只有 29 个拿到了
系数。早期 ±20% 的网格（4 个马赫）崩 5%～10%，Ma = 0.6 尤其脆弱（80 个几何里崩 4 个；
同一个几何换成 0.5999 或 0.6001 就正常）。马赫越密、越靠近 DATCOM 内部表格节点，越容易
踩到。

**派发器没有"放弃"机制**：`_claim_rows` 只按 `geometry_id` 排序、`claimed_at IS NULL`
过滤，`attempts` 不参与筛选；失败后任务被置回 `pending` 并累加 `attempts`，于是排在最
前面的坏几何会被永远重复领取，队列直接堵死。批量运行时必须人工把算不出来的那几个几何
的 `datcom_task` 行清掉（保留 `geometry` 与 `report` 作为"这条算不出来"的证据），队列
才会继续往下走。

要把这批设计点补齐，唯一的办法是让 `DATCOM/scripts/01_batch_datcom.py` 按
"(几何, 高度, 马赫数)" 而不是 "(几何, 高度)" 分批调用——那属于改抓取/生成逻辑，不在
本目录权限内，需要单独确认。

其余限制：

- 飞行高度固定 0 m；
- `datcom_task.log_path` 在低保真链路上仍为 NULL（历史遗留）；
- `origin` 只有 `human` / `active_learning` 两个合法值，设计集的来源记在 `label` 列
  （`v2-g007-c03`、`v3-g001-c05` 这种）；
- 点云是"按 CFD 关键部位加密"的采样，**点数不等于面积**，描述子里的"占比"只是加了密的
  面积代理，只在不同几何之间做相对比较。

## 7. 产物与清理

`artifacts/` 整个目录不入库（`.gitignore` 里有 `/ML_training/artifacts/`）：

- `artifacts/design/` 设计表（可随时用同一个 `--seed` 重新生成）
- `artifacts/pc_cache/` 点云采样缓存与 `--check` 报告（删掉只会让下次慢几十秒）
- `artifacts/gpr/<run_id>/` 结构化特征 GPR 的产物
- `artifacts/pc_models/<run_id>/` 点云两条通路的产物（`04` 与 `03` 共用这个目录）
- `artifacts/.cache/` matplotlib 字体缓存

DATCOM 的算例归档仍按主 README 的约定落在 `data_lib/runs/low/<geometry_id>/`，
点云落在 `data_lib/datasets/point_clouds/<geometry_id>/`（两者都在 `.gitignore` 里）。
