<#
.SYNOPSIS
    单工况手工网格入口：一个几何 × 一个工况 → 一次 Fluent Meshing。

.DESCRIPTION
    把手工画一次网格的十几个步骤收成一个命令：查库 → 定位并核对模型 → 算边界层 →
    建暂存目录 → 复制成 missile.scdoc → 生成 run-id 与产物路径 → 调 run_meshing.cmd →
    取退出码 → 读 run.json / quality.json 判 PASSED/FAILED/STOPPED → 打印关键信息与日志位置。

    与自动派发的分工（这是本脚本的边界，不要越过）：
      * 查库、算边界层、给路径由 scripts\mesh_plan.py 完成（只读：不写库、不建目录）；
      * 复制模型与启动 Fluent 由本脚本完成；
      * 状态推进与入库仍然只有 dispatch.py / review.py / db.py 一条路。**手工运行不写任何
        数据库状态**，因此它也不会（也不能）被 review.py 当成一次过审的网格 —— 那是
        `dispatch.py --stage fluent_meshing` 的职责。要入库必须走派发。

    不会覆盖任何已有产物：运行目录、网格文件、模型暂存目录三者都由 mesh_runner.py /
    本脚本独占创建，已存在就直接报错退出。

.PARAMETER GeometryId
    geometry 表的 geometry_id（例如 g48ee1449b30c）。必填。

.PARAMETER ConditionId
    condition 表的 condition_id（例如 cc0bead8ebf3d）。必填，且必须属于该几何。

.PARAMETER ModelRunId
    可选：指定用哪一次建模运行过审的 .scdoc。不给则用 geometry_state.model_path
    （建模审核通过时写下的那一份）。

.PARAMETER MeshRunId
    可选：指定本次网格 run-id。不给则按 <geometry_id>__<condition_id>__<UTC 时间戳> 生成。
    已存在于库里或目录已存在都会报错。

.PARAMETER Database
    库文件路径。优先级与 scripts\db.py 一致：本参数 > 环境变量 MISSILE_DB > workspace.json。

.PARAMETER Launcher
    替代的启动器（默认 fluent_meshing\run_meshing.cmd）。只用于不启动 Fluent 的调用链
    自检：指向一个会自己写 run.json 的替身脚本。正常调试不要改它。

.PARAMETER Python
    跑 mesh_plan.py 的解释器（默认 PATH 里的 python）。它只用标准库；PyFluent 的
    Python 3.10/3.11 由 run_meshing.cmd 自己按既有优先级解析，这里不碰。

.PARAMETER Processors
    Fluent 进程数（-n）。不给就用 mesh_runner.py 的默认值 12。

.PARAMETER StartTimeout
    等 Fluent 启动就绪的秒数。不给就用 mesh_runner.py 的默认值 300。

.PARAMETER Timeout
    整个网格流程的总时限（秒）。不给就用 mesh_runner.py 的默认值 900。

.PARAMETER StopAfter
    分段调试：运行到指定步骤停止（import/sizing/surface/describe/share/regions/
    update-regions/bl/volume）。停止时状态是 STOPPED，**没有做完整验收**。

.PARAMETER DrawSizeControl
    局部尺寸控制是否画尺寸框（true/false）。不给就用 mesh_missile.py 的默认值。

.PARAMETER ShowGui
    显示 Fluent 界面（原样传给 run_meshing.cmd）。

.PARAMETER KeepFluent
    结束时保留 Fluent 会话（配合 -ShowGui 手工检查）。

.PARAMETER PlanOnly
    只做参数检查、查库、模型核对与边界层计算，复制都不做，更不启动 Fluent。

.PARAMETER KeepStagedModel
    保留模型暂存副本（默认跑完就删，和 dispatch.py 一致）。排障时用。

.EXAMPLE
    .\scripts\mesh-one.ps1 -GeometryId "g48ee1449b30c" -ConditionId "cc0bead8ebf3d" -ModelRunId "g48ee1449b30c__shared__20261129T040000Z"

.EXAMPLE
    # 只检查参数、模型与边界层设计值，不启动 Fluent
    .\scripts\mesh-one.ps1 -GeometryId "g48ee1449b30c" -ConditionId "cc0bead8ebf3d" -PlanOnly

.EXAMPLE
    # 分段调试：只跑完 sizing 就停，开界面看
    .\scripts\mesh-one.ps1 -GeometryId "g48ee1449b30c" -ConditionId "cc0bead8ebf3d" -StopAfter sizing -ShowGui -KeepFluent

.NOTES
    退出码：0 = PASSED（两道独立检查通过）、1 = FAILED、2 = 前置校验/启动前失败、
    3 = STOPPED（分段调试主动停止，未做完整验收）。
    日志：<run 目录>\pipeline.log、supervisor.log；本脚本自己的记录在
    data_lib\runtime\logs\manual_mesh_<mesh_run_id>.log。
#>
[CmdletBinding()]
param(
    [string]$GeometryId,
    [string]$ConditionId,
    [string]$ModelRunId,
    [string]$MeshRunId,
    [string]$Database,
    [string]$Launcher,
    [string]$Python,
    [int]$Processors = 0,
    [int]$StartTimeout = 0,
    [int]$Timeout = 0,
    [ValidateSet('import', 'sizing', 'surface', 'describe', 'share', 'regions', 'update-regions', 'bl', 'volume')]
    [string]$StopAfter,
    [ValidateSet('true', 'false')]
    [string]$DrawSizeControl,
    [switch]$ShowGui,
    [switch]$KeepFluent,
    [switch]$PlanOnly,
    [switch]$KeepStagedModel
)

$ErrorActionPreference = 'Stop'

# =============================================================================
# 0. 输入 / 输出 / 参数配置（路径与退出码）
# =============================================================================
# 输入：-GeometryId / -ConditionId（必填，库里的两段 id）、-ModelRunId（可选，默认取
#   geometry_state.model_path）、-MeshRunId（可选，默认 <geometry_id>__<condition_id>__<UTC 时间戳>）、
#   -Database（可选，优先级与 scripts\db.py 一致：本参数 > MISSILE_DB > workspace.json）。
#   运行参数（-Processors / -StartTimeout / -Timeout / -StopAfter / -DrawSizeControl /
#   -ShowGui / -KeepFluent）不给就用 mesh_runner.py / mesh_missile.py 的默认值，本文件不另定一份。
# 输出：<工作区>\data_lib\runs\high\fluent_meshing\<mesh_run_id>\（由 mesh_runner.py 独占创建：
#   run.json / pipeline.log / supervisor.log / quality.json / mesh-inspection.json / *.msh.h5）；
#   失败时该目录被移到 <feedbackRoot>\fluent_meshing\<mesh_run_id>\；
#   本脚本自己的记录：<工作区>\data_lib\runtime\logs\manual_mesh_<mesh_run_id>.log。
#   本脚本不写数据库。
# 路径基准：只有下面两个路径相对本脚本（$PSScriptRoot）；其余全部路径由 scripts\mesh_plan.py
#   按工作区根给出，与 dispatch.py 用的是同一套目录约定。工作区根认 MISSILE_WORKSPACE。
# =============================================================================
$script:RepoRoot = Split-Path -Parent $PSScriptRoot
$script:PlanScript = Join-Path $PSScriptRoot 'mesh_plan.py'
$script:DefaultLauncher = Join-Path $script:RepoRoot 'fluent_meshing\run_meshing.cmd'
# 退出码：与 run_meshing.cmd 的语义对齐，另把 STOPPED 单独分出来（脚本化时能区分）。
$script:ExitPassed = 0
$script:ExitFailed = 1
$script:ExitPrecheck = 2
$script:ExitStopped = 3

# 失败阶段词：这里只写本脚本自己产生的阶段（查库/边界层阶段由 mesh_plan.py 给出）。
$script:StageArgument = '参数不合法'
$script:StagePython = '调用计划步骤失败'
$script:StageCopy = '模型复制失败'
$script:StageLaunch = 'Fluent 启动失败'
$script:StageRunDirExists = '运行目录已被占用'
$script:StageUnknown = '未产出可验收的运行记录'

# =============================================================================
# 1. 输出工具
# =============================================================================
function Write-Step {
    param([string]$Text)
    Write-Host ""
    Write-Host "== $Text" -ForegroundColor Cyan
}

function Write-Kv {
    param([string]$Label, [string]$Value)
    Write-Host ("  {0}：{1}" -f $Label, $Value)
}

function Write-WarningLine {
    param([string]$Text)
    Write-Host "  警告：$Text" -ForegroundColor Yellow
}

function Write-Failure {
    <#
        失败时先写清"失败阶段"，再写细节。不要只打印一句"运行失败"。
    #>
    param([string]$Stage, [string]$Detail)
    Write-Host ""
    Write-Host "网格运行失败" -ForegroundColor Red
    Write-Host ("  失败阶段：{0}" -f $Stage) -ForegroundColor Red
    if ($Detail) { Write-Host ("  原因：{0}" -f $Detail) }
}

function Exit-Precheck {
    param([string]$Stage, [string]$Detail, [string]$LogPath)
    Write-Failure -Stage $Stage -Detail $Detail
    if ($LogPath) {
        Write-ManualLog -Path $LogPath -Lines @(
            "失败阶段：$Stage", "原因：$Detail", "时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')")
        Write-Host ("  本次记录：{0}" -f $LogPath)
    }
    exit $script:ExitPrecheck
}

# =============================================================================
# 2. 计划步骤（只读查库 + 边界层计算，见 scripts\mesh_plan.py）
# =============================================================================
function Resolve-PythonExecutable {
    if ($Python) {
        $resolved = (Get-Command $Python -ErrorAction SilentlyContinue)
        if (-not $resolved) { Exit-Precheck -Stage $script:StagePython -Detail "找不到解释器：$Python" }
        return $resolved.Source
    }
    $candidate = (Get-Command python.exe -ErrorAction SilentlyContinue)
    if (-not $candidate) {
        Exit-Precheck -Stage $script:StagePython -Detail 'PATH 里没有 python.exe：计划步骤用哪一份 python 都行（只用标准库），但必须有'
    }
    return $candidate.Source
}

function Invoke-PlanStep {
    <#
        调 mesh_plan.py 拿计划 JSON。它把中文转义成 \uXXXX（整行 ASCII），
        所以这里怎么解码都不会乱码；只需要挑出那一行 JSON。
    #>
    param([string]$PythonPath, [string]$PlanScript)

    $argv = @($PlanScript, '--geometry-id', $GeometryId, '--condition-id', $ConditionId)
    if ($ModelRunId) { $argv += @('--model-run-id', $ModelRunId) }
    if ($MeshRunId) { $argv += @('--mesh-run-id', $MeshRunId) }
    if ($Database) { $argv += @('--database', $Database) }

    $lines = & $PythonPath @argv 2>&1 | ForEach-Object { "$_" }
    $exit = $LASTEXITCODE
    $jsonLine = $lines | Where-Object { "$_" -match '^\s*\{' } | Select-Object -Last 1
    if (-not $jsonLine) {
        $tail = ($lines | Select-Object -Last 8) -join [Environment]::NewLine
        Exit-Precheck -Stage $script:StagePython -Detail ("mesh_plan.py 退出码 {0}，没有输出可解析的 JSON：`n{1}" -f $exit, $tail)
    }
    $plan = $jsonLine | ConvertFrom-Json
    return [pscustomobject]@{ Plan = $plan; Exit = $exit }
}

# =============================================================================
# 3. 复制模型（独占 + 逐字节核对）
# =============================================================================
function Copy-ModelToStage {
    <#
        把原始 .scdoc 复制成 <暂存目录>\missile.scdoc。原始文件**只读**：SpaceClaim 文档
        一旦被重新保存，字节就变，run.json 里的 sha256 随之失配，证据链直接断掉。
        复制完再量一次 SHA256，确认复制没有半截或串文件。
    #>
    param($Plan)

    $stageDir = $Plan.paths.stageDir
    $stagedPath = $Plan.paths.stagedModel
    try {
        # 目录独占创建：已存在时 New-Item 直接抛错，绝不覆盖。
        New-Item -ItemType Directory -Path $stageDir -ErrorAction Stop | Out-Null
        Copy-Item -LiteralPath $Plan.model.path -Destination $stagedPath -ErrorAction Stop
    }
    catch {
        $detail = "{0}`n  源：{1}`n  目标：{2}" -f $_.Exception.Message, $Plan.model.path, $stagedPath
        Exit-Precheck -Stage $script:StageCopy -Detail $detail -LogPath $Plan.paths.manualLog
    }
    $copy = Get-Item -LiteralPath $stagedPath -ErrorAction SilentlyContinue
    if (-not $copy) {
        Exit-Precheck -Stage $script:StageCopy -Detail "复制后找不到暂存副本：$stagedPath" -LogPath $Plan.paths.manualLog
    }
    $hash = (Get-FileHash -LiteralPath $stagedPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $sizeMatches = ([int64]$copy.Length -eq [int64]$Plan.model.size)
    $hashMatches = ($hash -eq [string]$Plan.model.sha256)
    if (-not ($sizeMatches -and $hashMatches)) {
        $sizes = "{0}/{1}" -f $copy.Length, $Plan.model.size
        $hashes = "{0}/{1}" -f $hash, $Plan.model.sha256
        $detail = "暂存副本与原始模型不一致（大小 $sizes，sha256 $hashes）"
        Exit-Precheck -Stage $script:StageCopy -Detail $detail -LogPath $Plan.paths.manualLog
    }
    return [pscustomobject]@{ Path = $stagedPath; Sha256 = $hash; Size = [int64]$copy.Length }
}

# =============================================================================
# 4. 启动 run_meshing.cmd
# =============================================================================
function Resolve-LauncherPath {
    param([string]$Explicit)
    $candidate = if ($Explicit) { $Explicit } else { $script:DefaultLauncher }
    if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        Exit-Precheck -Stage $script:StageLaunch -Detail "启动器不存在：$candidate（默认是 fluent_meshing\run_meshing.cmd）"
    }
    return (Resolve-Path -LiteralPath $candidate).Path
}

function New-LauncherArguments {
    <#
        .cmd 必须经 cmd /c 启动；边界层四个参数原样透传 mesh_plan.py 算出来的字符串
        （格式与 dispatch.py 完全一致），这里不重新格式化、不兜底默认值。

        为什么中间多一个 `call`：cmd /c 有一条老规则——如果 /c 后面第一个字符是引号，
        就把整行的第一个和最后一个引号都删掉。工作区路径含空格时
        （`cmd /c "D:\my work\run_meshing.cmd" --geometry "..."`）启动器会被截成
        `D:\my`，cmd 报"不是内部或外部命令"。把 `call` 放在 /c 后面，第一个 token
        不再是引号，规则不触发；启动器仍是独立带引号参数，`%*` 转发与 `exit /b`
        的退出码都不变（0/1/2/7 都实测过透传一致）。
    #>
    param($Plan, [string]$LauncherPath)

    $argv = @(
        '/c', 'call', $LauncherPath,
        '--geometry', $Plan.paths.stagedModel,
        '--run-id', $Plan.runId,
        '--out', $Plan.paths.meshOut,
        '--condition-id', $Plan.conditionId,
        '--first-height', [string]$Plan.cli.firstHeight,
        '--layers', [string]$Plan.cli.layers,
        '--growth-rate', [string]$Plan.cli.growthRate,
        '--y-plus-target', [string]$Plan.cli.yPlusTarget
    )
    if ($Processors -gt 0) { $argv += @('-n', "$Processors") }
    if ($StartTimeout -gt 0) { $argv += @('--start-timeout', "$StartTimeout") }
    if ($Timeout -gt 0) { $argv += @('--timeout', "$Timeout") }
    if ($StopAfter) { $argv += @('--stop-after', $StopAfter) }
    if ($DrawSizeControl) { $argv += @('--draw-size-control', $DrawSizeControl) }
    if ($ShowGui) { $argv += '--show-gui' }
    if ($KeepFluent) { $argv += '--keep-fluent' }
    return $argv
}

function Invoke-MeshLauncher {
    # cmd.exe 的输出直接进控制台（几十万行的 Fluent 日志没必要在 PowerShell 里再转一遍）；
    # 权威日志本来就在运行目录的 pipeline.log / supervisor.log 里。
    # 必须用 Out-Host：否则子进程的 stdout 会变成函数的"返回值"，和退出码混在一起。
    param([string[]]$Arguments)
    & cmd.exe @Arguments | Out-Host
    return [int]$LASTEXITCODE
}

# =============================================================================
# 5. 读证据并判定状态
# =============================================================================
function Read-JsonFile {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try {
        $text = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
        if (-not $text.Trim()) { return $null }
        return ($text | ConvertFrom-Json)
    }
    catch {
        return $null
    }
}

function Find-RunDirectory {
    <#
        失败时 supervisor 会把整个运行目录移到 feedback\<stage>\<run-id>\，所以两个位置
        都要看：先认有 run.json 的那一个，再退回"目录存在但没 run.json"的那一个。
    #>
    param($Plan)

    foreach ($candidate in @($Plan.paths.runDir, $Plan.paths.feedbackDir)) {
        if ($candidate -and (Test-Path -LiteralPath (Join-Path $candidate 'run.json') -PathType Leaf)) {
            return $candidate
        }
    }
    foreach ($candidate in @($Plan.paths.runDir, $Plan.paths.feedbackDir)) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Container)) {
            return $candidate
        }
    }
    return $null
}

function Get-RunVerdict {
    <#
        PASSED / STOPPED / FAILED 的判定，以及失败落在哪个阶段。
        输入是 mesh_runner 写出的 run.json（权威记录）与进程退出码；跑之前就崩掉时
        run.json 不存在，只能按退出码说话。
    #>
    param(
        [int]$ExitCode,
        [string]$RunDirectory,
        $RunJson,
        $Quality
    )
    $result = [pscustomobject]@{
        Status = 'UNKNOWN'; Stage = $script:StageUnknown; Detail = ''; Verified = $false
    }
    if ($null -eq $RunJson) {
        $result.Status = 'FAILED'
        if ($ExitCode -eq 2) {
            $result.Stage = $script:StageLaunch
            $result.Detail = 'run_meshing.cmd 退出码 2：没找到 Python 3.10/3.11 解释器（PyFluent 环境），或运行目录/输出路径被拒'
        }
        elseif ($ExitCode -eq 3) {
            $result.Stage = $script:StageLaunch
            $result.Detail = 'run_meshing.cmd 退出码 3：入口脚本 fluent_meshing\mesh_missile.py 不存在'
        }
        elseif ($ExitCode -eq 0) {
            $result.Detail = '退出码 0，但运行目录里没有 run.json：没有可验收的证据'
        }
        else {
            $result.Detail = ("退出码 {0}，且运行目录里没有 run.json（Fluent 在写记录之前就退出了）" -f $ExitCode)
        }
        if (-not $RunDirectory) {
            $result.Detail += '；连运行目录都没建立，先看控制台输出与 data_lib\runtime\logs 下的派发日志'
        }
        return $result
    }

    $status = [string]$RunJson.status
    $verified = [bool]($RunJson.verification.runtimeVerified)
    $errorType = [string]$RunJson.error.type
    $errorMessage = [string]$RunJson.error.message
    $result.Verified = $verified

    if ($status -eq 'PASSED') {
        if ($verified) {
            $result.Status = 'PASSED'
            $result.Stage = ''
            $result.Detail = '两道独立检查都通过（worker 内检查 + 独立 Python 3.13 复核）'
            if ($ExitCode -ne 0) {
                $result.Detail += ("；但进程退出码是 {0}（不是 0），留意 Fluent 关闭阶段的报错" -f $ExitCode)
            }
        }
        else {
            $result.Status = 'FAILED'
            $result.Stage = '独立 Python 复核失败'
            $result.Detail = 'run.json 记 PASSED，但 verification.runtimeVerified 不是 true：第二道独立复核没有通过'
        }
        return $result
    }
    if ($status -eq 'STOPPED') {
        $result.Status = 'STOPPED'
        $result.Stage = ''
        $result.Detail = '分段调试主动停止（--stop-after），没有做完整验收，产物不能当合格网格用'
        return $result
    }

    $result.Status = 'FAILED'
    if ($errorType -eq 'TimeoutError' -or $errorMessage -match 'exceeded total runtime limit') {
        $result.Stage = '网格生成超时'
        $result.Detail = "整个网格流程超过总时限被终止（用 -Timeout 放宽，或先用 -StopAfter 分段确认卡在哪一步）：$errorMessage"
    }
    elseif ($errorMessage -match 'inspection' -or $errorMessage -match 'isolated mesh') {
        $result.Stage = '独立 Python 复核失败'
        $result.Detail = "第二道检查（隔离开的 Python 3.13 + .mesh_inspect_deps_313 重新读 .msh.h5）失败：$errorMessage"
    }
    elseif ($errorMessage -match 'Run directory already exists' -or $errorMessage -match 'already exists') {
        $result.Stage = $script:StageRunDirExists
        $result.Detail = "运行目录/输出文件已存在（独占创建，不覆盖）：$errorMessage"
    }
    else {
        $result.Stage = '网格质量检查失败'
        $result.Detail = "$errorType：$errorMessage"
        if ($null -ne $Quality -and $null -ne $Quality.minimumOrthogonalQuality) {
            $result.Detail += ("；quality.json 里最小正交质量 {0}" -f $Quality.minimumOrthogonalQuality)
        }
    }
    return $result
}

# =============================================================================
# 6. 汇总与手工运行记录
# =============================================================================
function Format-LogLine {
    param([string]$Label, [string]$Value)
    return ("{0}：{1}" -f $Label, $Value)
}

function New-SummaryLines {
    param($Plan, $RunDirectory, $Verdict, [int]$ExitCode, $Quality, $Inspection)

    $alphaLine = 'Ma {0} / alpha {1} deg / h {2} m' -f $Plan.condition.mach, $Plan.condition.alphaDeg, $Plan.condition.altitudeM
    $lines = @(
        (Format-LogLine 'geometry_id' $Plan.geometryId),
        (Format-LogLine 'condition_id' ("{0}（{1}）" -f $Plan.conditionId, $alphaLine)),
        (Format-LogLine 'model_run_id' $Plan.model.runId),
        (Format-LogLine 'mesh_run_id' $Plan.runId),
        (Format-LogLine '模型文件（本次输入副本）' $Plan.paths.stagedModel),
        (Format-LogLine '模型原始路径' $Plan.model.path),
        (Format-LogLine '模型 SHA256' $Plan.model.sha256),
        (Format-LogLine '网格输出路径' $Plan.paths.meshOut),
        (Format-LogLine '首层高度' ("{0} mm" -f $Plan.boundaryLayer.first_height_mm)),
        (Format-LogLine '边界层层数' ("{0}" -f $Plan.boundaryLayer.n_layers)),
        (Format-LogLine '增长率' ("{0}" -f $Plan.boundaryLayer.growth_rate)),
        (Format-LogLine '目标 y+' ("{0}" -f $Plan.boundaryLayer.y_plus_target)),
        (Format-LogLine '边界层堆叠厚度' ("{0} mm（delta {1} mm）" -f $Plan.boundaryLayer.bl_thickness_mm, ([double]$Plan.boundaryLayer.delta_m * 1000))),
        (Format-LogLine 'Fluent Meshing 退出码' ("{0}" -f $ExitCode)),
        (Format-LogLine '最终验收状态' ("{0}{1}" -f $Verdict.Status, $(if ($Verdict.Stage) { "（失败阶段：$($Verdict.Stage)）" } else { '' }))),
        (Format-LogLine '验收说明' $Verdict.Detail)
    )
    if ($null -ne $Quality) {
        if ($null -ne $Quality.minimumOrthogonalQuality) {
            $lines += (Format-LogLine '最小正交质量' ("{0}" -f $Quality.minimumOrthogonalQuality))
        }
        if ($null -ne $Quality.minimumCellVolume) {
            $lines += (Format-LogLine '最小单元体积' ("{0}" -f $Quality.minimumCellVolume))
        }
    }
    if ($null -ne $Inspection) {
        if ($null -ne $Inspection.cellCount) { $lines += (Format-LogLine '单元数（独立复核）' ("{0}" -f $Inspection.cellCount)) }
        elseif ($null -ne $Inspection.cell_count) { $lines += (Format-LogLine '单元数（独立复核）' ("{0}" -f $Inspection.cell_count)) }
        if ($null -ne $Inspection.units) { $lines += (Format-LogLine '单位（独立复核）' ("{0}" -f $Inspection.units)) }
    }
    if ($RunDirectory) {
        $lines += (Format-LogLine '运行目录' $RunDirectory)
        foreach ($name in @('supervisor.log', 'pipeline.log', 'quality.json', 'mesh-inspection.json', 'run.json')) {
            $candidate = Join-Path $RunDirectory $name
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                $lines += (Format-LogLine ("日志/产物 " + $name) $candidate)
            }
        }
    }
    else {
        $lines += (Format-LogLine '运行目录' '（未建立：网格任务在创建运行目录之前就失败了）')
    }
    $lines += (Format-LogLine '本次手工运行记录' $Plan.paths.manualLog)
    $lines += (Format-LogLine '数据库' '未改动：手工运行不推进任务状态，也不入库（入库只能走 dispatch.py + review.py）')
    return $lines
}

function Write-ManualLog {
    <#
        本脚本自己的记录：命令行、计划、退出码、结论。写在工作区内的
        data_lib\runtime\logs\ 下，**不写进运行目录**——运行目录里的文件清单与 sha256
        是 run.json 的证据，事后往里加文件等于破坏证据链。
    #>
    param([string]$Path, [string[]]$Lines)
    if (-not $Path) { return }
    try {
        $directory = Split-Path -Parent $Path
        if (-not (Test-Path -LiteralPath $directory)) {
            New-Item -ItemType Directory -Path $directory -Force -ErrorAction Stop | Out-Null
        }
        $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
        $text = (@("# mesh-one.ps1 手工网格运行记录", "# 时间：$stamp") + $Lines) -join [Environment]::NewLine
        [System.IO.File]::WriteAllText($Path, $text + [Environment]::NewLine,
            (New-Object System.Text.UTF8Encoding($false)))
    }
    catch {
        Write-WarningLine ("手工运行记录写不进去（不影响网格结果）：{0}" -f $_.Exception.Message)
    }
}

# =============================================================================
# 7. 暂存副本清理
# =============================================================================
function Remove-StagedModel {
    param($Plan)
    if ($KeepStagedModel) {
        Write-Kv '暂存副本' ("保留：{0}" -f $Plan.paths.stageDir)
        return
    }
    $stageRoot = [System.IO.Path]::GetFullPath([string]$Plan.paths.stageRoot).TrimEnd('\', '/')
    $stageDir = [System.IO.Path]::GetFullPath([string]$Plan.paths.stageDir).TrimEnd('\', '/')
    # 删之前先核对解析出来的绝对路径：必须是 <stageRoot>\<runId> 这一层，别的一律不动。
    $expected = Join-Path $stageRoot ([string]$Plan.runId)
    if (-not (Test-Path -LiteralPath $stageDir -PathType Container)) { return }
    if ([string]::Compare($stageDir, $expected, $true) -ne 0) {
        Write-WarningLine ("暂存目录路径与预期不符，不删：{0}（预期 {1}）" -f $stageDir, $expected)
        return
    }
    try {
        Remove-Item -LiteralPath $stageDir -Recurse -Force -ErrorAction Stop
    }
    catch {
        Write-WarningLine ("暂存副本删不掉（不影响网格结果，可人工删）：{0}" -f $Plan.paths.stageDir)
    }
}

# =============================================================================
# 8. 主流程
# =============================================================================
# 允许 `. .\scripts\mesh-one.ps1` 只加载上面的函数（写测试时用），不执行主流程。
if ($MyInvocation.InvocationName -eq '.') { return }

Write-Host "单工况网格运行（手工调试入口）" -ForegroundColor White

# ---- 8.1 参数 ----
if (-not $GeometryId -or -not $ConditionId) {
    Write-Failure -Stage $script:StageArgument -Detail '必须同时给 -GeometryId 与 -ConditionId（留空不等于默认值，这里没有默认工况）'
    Write-Host '  例：.\scripts\mesh-one.ps1 -GeometryId "g48ee1449b30c" -ConditionId "cc0bead8ebf3d"'
    exit $script:ExitPrecheck
}
if (-not (Test-Path -LiteralPath $script:PlanScript -PathType Leaf)) {
    Write-Failure -Stage $script:StagePython -Detail "缺少计划步骤脚本：$($script:PlanScript)"
    exit $script:ExitPrecheck
}

# ---- 8.2 查库 + 算边界层 ----（只读；失败时给出失败阶段）
Write-Step '第 1 步：查库、核对模型、计算边界层设计值'
$pythonPath = Resolve-PythonExecutable
$planResult = Invoke-PlanStep -PythonPath $pythonPath -PlanScript $script:PlanScript
$plan = $planResult.Plan
if (-not $plan.ok) {
    Write-Failure -Stage ([string]$plan.stage) -Detail ([string]$plan.message)
    Write-Host ("  失败代码：{0}" -f $plan.code)
    exit $script:ExitPrecheck
}
Write-Kv 'geometry_id' ([string]$plan.geometryId)
Write-Kv 'condition_id' ("{0}（Ma {1} / alpha {2} deg / h {3} m）" -f $plan.conditionId, $plan.condition.mach, $plan.condition.alphaDeg, $plan.condition.altitudeM)
Write-Kv 'model_run_id' ([string]$plan.model.runId)
Write-Kv '模型文件' ("{0}（sha256 {1}…）" -f $plan.model.path, ([string]$plan.model.sha256).Substring(0, 16))
Write-Kv '首层高度' ("{0} mm / {1} 层 / 增长率 {2} / y+ {3}" -f $plan.boundaryLayer.first_height_mm, $plan.boundaryLayer.n_layers, $plan.boundaryLayer.growth_rate, $plan.boundaryLayer.y_plus_target)
Write-Kv '网格 run-id' ([string]$plan.runId)
Write-Kv '网格输出' ([string]$plan.paths.meshOut)
foreach ($warning in @($plan.warnings)) {
    if ($warning) { Write-WarningLine ([string]$warning) }
}

if ($PlanOnly) {
    Write-Step '只生成计划（-PlanOnly）：没有复制模型，也没有启动 Fluent'
    Write-Kv '暂存副本（将创建）' ([string]$plan.paths.stagedModel)
    Write-Kv '运行目录（将创建）' ([string]$plan.paths.runDir)
    Write-Kv '手工记录' ([string]$plan.paths.manualLog)
    Write-ManualLog -Path $plan.paths.manualLog -Lines @(
        '模式：-PlanOnly（只做检查，未复制模型、未启动 Fluent）',
        (Format-LogLine 'geometry_id' ([string]$plan.geometryId)),
        (Format-LogLine 'condition_id' ([string]$plan.conditionId)),
        (Format-LogLine 'model_run_id' ([string]$plan.model.runId)),
        (Format-LogLine 'mesh_run_id' ([string]$plan.runId)),
        (Format-LogLine '模型文件' ([string]$plan.model.path)),
        (Format-LogLine '首层高度' ("{0} mm / {1} 层 / 增长率 {2} / y+ {3}" -f $plan.boundaryLayer.first_height_mm, $plan.boundaryLayer.n_layers, $plan.boundaryLayer.growth_rate, $plan.boundaryLayer.y_plus_target)),
        (Format-LogLine '网格输出（未生成）' ([string]$plan.paths.meshOut))
    )
    exit $script:ExitPassed
}

# ---- 8.3 启动器（先确认再复制：复制是几个 GB 的 I/O，启动器不存在就没必要做）----
Write-Step '第 2 步：确认 Fluent Meshing 启动器'
$launcherPath = Resolve-LauncherPath -Explicit $Launcher
Write-Kv '启动器' $launcherPath

# ---- 8.4 模型暂存副本（独占，missile.scdoc）----
Write-Step '第 3 步：建立模型暂存目录并复制为 missile.scdoc'
$staged = Copy-ModelToStage -Plan $plan
Write-Kv '暂存副本' ("{0}（sha256 已核对）" -f $staged.Path)

# ---- 8.5 启动 Fluent Meshing ----
$launchArgs = New-LauncherArguments -Plan $plan -LauncherPath $launcherPath
Write-Step '第 4 步：启动 Fluent Meshing'
Write-Kv '启动命令' ('cmd /c call "' + $launcherPath + '" …')
Write-Host '  （Fluent 的控制台输出直接跟在下面；权威日志在运行目录的 pipeline.log / supervisor.log）'
$meshExit = Invoke-MeshLauncher -Arguments $launchArgs
Write-Kv 'Fluent Meshing 退出码' ("{0}" -f $meshExit)

# ---- 8.6 读证据、判定状态 ----
Write-Step '第 5 步：读取运行记录并判定验收状态'
$runDirectory = Find-RunDirectory -Plan $plan
$runJson = $null
$quality = $null
$inspection = $null
if ($runDirectory) {
    $runJson = Read-JsonFile -Path (Join-Path $runDirectory 'run.json')
    $quality = Read-JsonFile -Path (Join-Path $runDirectory 'quality.json')
    $inspection = Read-JsonFile -Path (Join-Path $runDirectory 'mesh-inspection.json')
}
$verdict = Get-RunVerdict -ExitCode $meshExit -RunDirectory $runDirectory -RunJson $runJson -Quality $quality

# ---- 8.7 汇总 ----
$summary = New-SummaryLines -Plan $plan -RunDirectory $runDirectory -Verdict $verdict -ExitCode $meshExit -Quality $quality -Inspection $inspection
Write-Step '本次运行汇总'
foreach ($line in $summary) { Write-Host ("  " + $line) }

$logLines = @(
    '模式：完整网格运行',
    (Format-LogLine '命令行' ('cmd /c call "' + $launcherPath + '" ' + (($launchArgs | Select-Object -Skip 3) -join ' ')))
) + $summary
Write-ManualLog -Path $plan.paths.manualLog -Lines $logLines

# ---- 8.8 清理暂存副本 ----
Remove-StagedModel -Plan $plan

if ($verdict.Status -eq 'PASSED') {
    Write-Host ""
    Write-Host "结论：PASSED（两道独立检查通过）" -ForegroundColor Green
    Write-Host '  这只是手工运行：要把这次结果入库，必须走 python scripts\dispatch.py --stage fluent_meshing --once'
    exit $script:ExitPassed
}
if ($verdict.Status -eq 'STOPPED') {
    Write-Host ""
    Write-Host "结论：STOPPED（分段调试主动停止，未做完整验收）" -ForegroundColor Yellow
    exit $script:ExitStopped
}
Write-Host ""
Write-Host ("结论：FAILED（失败阶段：{0}）" -f $verdict.Stage) -ForegroundColor Red
exit $script:ExitFailed
