param([switch]$ApplyExisting)

$ErrorActionPreference = 'Stop'

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$isAdministrator = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdministrator) {
    $arguments = '-NoProfile -ExecutionPolicy Bypass -STA -File "{0}"' -f $PSCommandPath
    Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments
    exit
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$ModuleRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$SchedulePath = Join-Path $ModuleRoot 'schedule.json'
$AccountsPath = Join-Path $ModuleRoot 'accounts.json'
$InstallerPath = Join-Path $ModuleRoot 'install_hermes_cron.ps1'
$RuntimePath = Join-Path $ModuleRoot 'runtime'
$Hermes = Join-Path $env:LOCALAPPDATA 'hermes\hermes-agent\venv\Scripts\hermes.exe'
$JobsPath = Join-Path $env:LOCALAPPDATA 'hermes\cron\jobs.json'
$GatewayTaskName = 'Hermes Gateway'
$GatewayPidPath = Join-Path $env:LOCALAPPDATA 'hermes\gateway.pid'

function Read-Schedule {
    Get-Content -LiteralPath $SchedulePath -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Save-Schedule([string]$start, [string]$end, [int]$minMinutes, [int]$maxMinutes) {
    if ($start -notmatch '^(?:[01]?\d|2[0-3]):[0-5]\d$' -or $end -notmatch '^(?:[01]?\d|2[0-3]):[0-5]\d$') {
        throw '时间格式应为 H:mm 或 HH:mm，例如 7:00 或 23:00。'
    }
    if ($minMinutes -le 0 -or $maxMinutes -lt $minMinutes) {
        throw '最大回复间隔必须大于或等于最小回复间隔。'
    }
    $startParts = $start.Split(':')
    $endParts = $end.Split(':')
    $start = '{0:D2}:{1:D2}' -f [int]$startParts[0], [int]$startParts[1]
    $end = '{0:D2}:{1:D2}' -f [int]$endParts[0], [int]$endParts[1]
    $hour, $minute = $start.Split(':')
    $value = [ordered]@{
        cronExpression = "$([int]$minute) $([int]$hour) * * *"
        windowStart = $start
        windowEnd = $end
        replyIntervalMinSeconds = $minMinutes * 60
        replyIntervalMaxSeconds = $maxMinutes * 60
    }
    $value | ConvertTo-Json | Set-Content -LiteralPath $SchedulePath -Encoding UTF8
}

function Invoke-Captured([string]$file, [string[]]$arguments) {
    $output = & $file @arguments 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { throw $output.Trim() }
    return $output.Trim()
}

function Stop-ActiveReplyRun {
    $supervisorPidFile = Join-Path $RuntimePath 'cron\launcher.pid'
    $pidFiles = @()
    if (Test-Path -LiteralPath $supervisorPidFile) { $pidFiles += Get-Item -LiteralPath $supervisorPidFile }
    $pidFiles += @(Get-ChildItem -LiteralPath $RuntimePath -Recurse -Filter 'runner.pid' -File -ErrorAction SilentlyContinue)
    $stopped = [System.Collections.Generic.List[int]]::new()

    # Stop the supervisor first. /T also stops account runners and their
    # ChromeDriver children, while leaving BitBrowser and Gateway running.
    foreach ($pidFile in $pidFiles) {
        $rawPid = (Get-Content -LiteralPath $pidFile.FullName -Raw -Encoding UTF8).Trim()
        if ($rawPid -notmatch '^\d+$') { continue }
        $processId = [int]$rawPid
        $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
        if (-not $process -or $process.ProcessName -notmatch '^pythonw?$') { continue }
        & taskkill.exe /PID $processId /T /F 2>&1 | Out-Null
        $stopped.Add($processId)
    }

    Get-ChildItem -LiteralPath $RuntimePath -Recurse -Filter '*.pid' -File -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue
    return @($stopped | Select-Object -Unique)
}

function Get-ActiveReplyRunText {
    $active = [System.Collections.Generic.List[string]]::new()
    Get-ChildItem -LiteralPath $RuntimePath -Recurse -Filter '*.pid' -File -ErrorAction SilentlyContinue | ForEach-Object {
        $rawPid = (Get-Content -LiteralPath $_.FullName -Raw -Encoding UTF8).Trim()
        if ($rawPid -match '^\d+$') {
            $process = Get-Process -Id ([int]$rawPid) -ErrorAction SilentlyContinue
            if ($process -and $process.ProcessName -match '^pythonw?$') {
                $active.Add("$($_.Directory.Name):$rawPid")
            }
        }
    }
    if ($active.Count -eq 0) { return '无' }
    return $active -join ', '
}

function Install-GatewayTask {
    if (-not (Test-Path -LiteralPath $Hermes)) { throw "未找到 Hermes：$Hermes" }

    # A live Gateway does not need to be restarted when only the reply schedule changes.
    if (Test-Path -LiteralPath $GatewayPidPath) {
        try {
            $pidRecord = Get-Content -LiteralPath $GatewayPidPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $gatewayProcess = Get-Process -Id ([int]$pidRecord.pid) -ErrorAction SilentlyContinue
            if ($gatewayProcess) { return "已在运行（PID $($pidRecord.pid)）" }
        } catch {
            # A stale or malformed PID file is handled by reinstalling the task below.
        }
    }

    $action = New-ScheduledTaskAction -Execute $Hermes -Argument 'gateway run' -WorkingDirectory (Split-Path -Parent $Hermes)
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $GatewayTaskName -Action $action -Trigger $trigger -Settings $settings -Description 'Keeps Hermes Gateway running for Cron jobs.' -RunLevel Highest -Force | Out-Null
    Start-ScheduledTask -TaskName $GatewayTaskName

    $deadline = (Get-Date).AddSeconds(12)
    do {
        Start-Sleep -Milliseconds 500
        $task = Get-ScheduledTask -TaskName $GatewayTaskName -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $GatewayPidPath) {
            try {
                $pidRecord = Get-Content -LiteralPath $GatewayPidPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $gatewayProcess = Get-Process -Id ([int]$pidRecord.pid) -ErrorAction SilentlyContinue
                if ($gatewayProcess) { return "已启动（PID $($pidRecord.pid)）" }
            } catch { }
        }
    } while ((Get-Date) -lt $deadline)
    throw 'Hermes Gateway 自启动任务已安装，但未检测到正在运行的 Gateway 进程。'
}

function Get-TaskStateText($state) {
    switch ([string]$state) {
        'Ready' { return '已就绪' }
        'Running' { return '运行中' }
        'Disabled' { return '已禁用' }
        default { return [string]$state }
    }
}

function Get-AccountOverview {
    $accounts = (Get-Content -LiteralPath $AccountsPath -Raw -Encoding UTF8 | ConvertFrom-Json).accounts
    $todayStart = (Get-Date).Date
    $sevenDayStart = $todayStart.AddDays(-6)
    $rows = [System.Collections.Generic.List[object]]::new()

    foreach ($account in @($accounts)) {
        $accountId = [string]$account.accountId
        $accountPath = Join-Path $RuntimePath $accountId
        $eventsPath = Join-Path $accountPath 'state\runner_events.jsonl'
        $runnerPidPath = Join-Path $accountPath 'runner.pid'
        $errorPath = Join-Path $accountPath 'runner_error.log'
        $todayReplies = 0
        $sevenDayReplies = 0
        $currentRunReplies = 0
        $lastReply = $null
        $lastRunStart = $null
        $lastRunComplete = $null

        if (Test-Path -LiteralPath $eventsPath) {
            Get-Content -LiteralPath $eventsPath -Encoding UTF8 | ForEach-Object {
                try { $event = $_ | ConvertFrom-Json } catch { $event = $null }
                if (-not $event -or -not $event.ts) { return }
                try { $eventAt = [datetimeoffset]::Parse([string]$event.ts).LocalDateTime } catch { return }
                if ($event.event -eq 'run_start') {
                    $lastRunStart = $eventAt
                    $currentRunReplies = 0
                } elseif ($event.event -eq 'run_complete') {
                    $lastRunComplete = $eventAt
                } elseif ($event.event -eq 'publish_confirmed') {
                    $currentRunReplies++
                    if ($eventAt -ge $sevenDayStart) { $sevenDayReplies++ }
                    if ($eventAt -ge $todayStart) { $todayReplies++ }
                    if (-not $lastReply -or $eventAt -gt $lastReply) { $lastReply = $eventAt }
                }
            }
        }

        $runner = $null
        if (Test-Path -LiteralPath $runnerPidPath) {
            $rawPid = (Get-Content -LiteralPath $runnerPidPath -Raw -Encoding UTF8).Trim()
            if ($rawPid -match '^\d+$') { $runner = Get-Process -Id ([int]$rawPid) -ErrorAction SilentlyContinue }
        }
        $hasError = (Test-Path -LiteralPath $errorPath) -and (Get-Item -LiteralPath $errorPath).Length -gt 0
        $runStatus = if ($runner) { '运行中' } elseif ($hasError) { '有错误' } elseif ($lastRunComplete) { '上一轮已完成' } elseif ($lastRunStart) { '上一轮未完成' } else { '等待计划' }
        $lastReplyText = if ($lastReply) { $lastReply.ToString('MM-dd HH:mm') } else { '无' }
        $errorText = if ($hasError) { '请查看日志' } else { '正常' }

        $rows.Add([pscustomobject]@{
            Account = $accountId
            Status = $runStatus
            CurrentRun = "$currentRunReplies/$([int]$account.dailyLimit)"
            SevenDays = $sevenDayReplies
            DailyLimit = [int]$account.dailyLimit
            LastReply = $lastReplyText
            Error = $errorText
        })
    }
    return $rows
}

function Get-StatusText {
    $lines = [System.Collections.Generic.List[string]]::new()
    $schedule = Read-Schedule
    $lines.Add("计划：每天 $($schedule.windowStart)-$($schedule.windowEnd)")
    $lines.Add("回复间隔：$([int]$schedule.replyIntervalMinSeconds / 60)-$([int]$schedule.replyIntervalMaxSeconds / 60) 分钟")
    $lines.Add("当前回复任务：$(Get-ActiveReplyRunText)")

    if (Test-Path -LiteralPath $JobsPath) {
        $registry = Get-Content -LiteralPath $JobsPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $job = @($registry.jobs | Where-Object { $_.name -eq 'x-multi-account-reply-nightly' }) | Select-Object -First 1
        if ($job) {
            $lines.Add("Cron：已启用=$($job.enabled)，下次执行=$($job.next_run_at)")
            $lines.Add("上次执行：$($job.last_run_at)，状态=$($job.last_status)")
        } else {
            $lines.Add('Cron：未注册')
        }
    } else {
        $lines.Add('Cron：未注册')
    }

    if (-not (Test-Path -LiteralPath $Hermes)) {
        $lines.Add('Gateway：未安装 Hermes')
    } else {
        $gatewayTask = Get-ScheduledTask -TaskName $GatewayTaskName -ErrorAction SilentlyContinue
        $gatewayPid = $null
        if (Test-Path -LiteralPath $GatewayPidPath) {
            try {
                $pidRecord = Get-Content -LiteralPath $GatewayPidPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $gatewayPid = [int]$pidRecord.pid
            } catch { $gatewayPid = $null }
        }
        $gatewayProcess = if ($gatewayPid) { Get-Process -Id $gatewayPid -ErrorAction SilentlyContinue } else { $null }
        if ($gatewayProcess) {
            $taskState = if ($gatewayTask) { Get-TaskStateText $gatewayTask.State } else { '未安装' }
            $lines.Add("Gateway：运行中（PID $gatewayPid），自启动任务 $taskState")
        } elseif ($gatewayTask) {
            $lines.Add("Gateway：未运行，自启动任务 $(Get-TaskStateText $gatewayTask.State)")
        } else {
            $lines.Add('Gateway：未运行，自启动任务未安装')
        }
    }

    try {
        $body = @{ page = 0; pageSize = 100 } | ConvertTo-Json -Compress
        $response = Invoke-RestMethod -Uri 'http://127.0.0.1:54345/browser/list' -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 5
        $lines.Add("比特浏览器：已连接，资料数=$($response.data.totalNum)")
    } catch {
        $lines.Add('比特浏览器：未连接')
    }
    return $lines -join [Environment]::NewLine
}

$form = New-Object System.Windows.Forms.Form
$form.Text = '多账号 X 自动回复'
$form.Size = New-Object System.Drawing.Size(860, 650)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.Font = New-Object System.Drawing.Font('Segoe UI', 10)

function Add-Label([string]$text, [int]$x, [int]$y) {
    $label = New-Object System.Windows.Forms.Label
    $label.Text = $text
    $label.Location = New-Object System.Drawing.Point($x, $y)
    $label.AutoSize = $true
    $form.Controls.Add($label)
}

Add-Label '每日开始时间（HH:mm）' 24 28
Add-Label '每日结束时间（HH:mm）' 310 28
Add-Label '最小回复间隔（分钟）' 24 92
Add-Label '最大回复间隔（分钟）' 310 92

$startBox = New-Object System.Windows.Forms.TextBox
$startBox.Location = New-Object System.Drawing.Point(24, 52)
$startBox.Size = New-Object System.Drawing.Size(250, 28)
$form.Controls.Add($startBox)

$endBox = New-Object System.Windows.Forms.TextBox
$endBox.Location = New-Object System.Drawing.Point(310, 52)
$endBox.Size = New-Object System.Drawing.Size(250, 28)
$form.Controls.Add($endBox)

$minBox = New-Object System.Windows.Forms.NumericUpDown
$minBox.Location = New-Object System.Drawing.Point(24, 116)
$minBox.Size = New-Object System.Drawing.Size(250, 28)
$minBox.Minimum = 1; $minBox.Maximum = 1440
$form.Controls.Add($minBox)

$maxBox = New-Object System.Windows.Forms.NumericUpDown
$maxBox.Location = New-Object System.Drawing.Point(310, 116)
$maxBox.Size = New-Object System.Drawing.Size(250, 28)
$maxBox.Minimum = 1; $maxBox.Maximum = 1440
$form.Controls.Add($maxBox)

$enableButton = New-Object System.Windows.Forms.Button
$enableButton.Text = '保存、安装并启动'
$enableButton.Location = New-Object System.Drawing.Point(24, 170)
$enableButton.Size = New-Object System.Drawing.Size(250, 38)
$form.Controls.Add($enableButton)

$refreshButton = New-Object System.Windows.Forms.Button
$refreshButton.Text = '刷新状态'
$refreshButton.Location = New-Object System.Drawing.Point(310, 170)
$refreshButton.Size = New-Object System.Drawing.Size(120, 38)
$form.Controls.Add($refreshButton)

$logsButton = New-Object System.Windows.Forms.Button
$logsButton.Text = '打开日志'
$logsButton.Location = New-Object System.Drawing.Point(440, 170)
$logsButton.Size = New-Object System.Drawing.Size(120, 38)
$form.Controls.Add($logsButton)

$statusBox = New-Object System.Windows.Forms.TextBox
$overviewLabel = New-Object System.Windows.Forms.Label
$overviewLabel.Text = '账号运行概览'
$overviewLabel.Location = New-Object System.Drawing.Point(24, 222)
$overviewLabel.AutoSize = $true
$form.Controls.Add($overviewLabel)

$accountGrid = New-Object System.Windows.Forms.DataGridView
$accountGrid.Location = New-Object System.Drawing.Point(24, 246)
$accountGrid.Size = New-Object System.Drawing.Size(796, 150)
$accountGrid.ReadOnly = $true
$accountGrid.AllowUserToAddRows = $false
$accountGrid.AllowUserToDeleteRows = $false
$accountGrid.AllowUserToResizeRows = $false
$accountGrid.RowHeadersVisible = $false
$accountGrid.SelectionMode = 'FullRowSelect'
$accountGrid.MultiSelect = $false
$accountGrid.AutoSizeColumnsMode = 'Fill'
$accountGrid.BackgroundColor = [System.Drawing.Color]::White
$accountGrid.ColumnHeadersHeightSizeMode = 'AutoSize'
[void]$accountGrid.Columns.Add('account', '账号')
[void]$accountGrid.Columns.Add('status', '状态')
[void]$accountGrid.Columns.Add('currentRun', '本轮回复')
[void]$accountGrid.Columns.Add('sevenDays', '近 7 天回复')
[void]$accountGrid.Columns.Add('dailyLimit', '每日上限')
[void]$accountGrid.Columns.Add('lastReply', '最近回复')
[void]$accountGrid.Columns.Add('error', '错误状态')
$form.Controls.Add($accountGrid)

$statusBox.Location = New-Object System.Drawing.Point(24, 426)
$statusBox.Size = New-Object System.Drawing.Size(796, 160)
$statusBox.Multiline = $true
$statusBox.ReadOnly = $true
$statusBox.ScrollBars = 'Vertical'
$statusBox.BackColor = [System.Drawing.Color]::White
$form.Controls.Add($statusBox)

$schedule = Read-Schedule
$startBox.Text = [string]$schedule.windowStart
$endBox.Text = [string]$schedule.windowEnd
$minBox.Value = [int]$schedule.replyIntervalMinSeconds / 60
$maxBox.Value = [int]$schedule.replyIntervalMaxSeconds / 60

$refresh = {
    try {
        $accountGrid.Rows.Clear()
        foreach ($row in Get-AccountOverview) {
            [void]$accountGrid.Rows.Add($row.Account, $row.Status, $row.CurrentRun, $row.SevenDays, $row.DailyLimit, $row.LastReply, $row.Error)
        }
        $statusBox.Text = "$(Get-StatusText)`r`n刷新时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
    } catch {
        $statusBox.Text = "状态读取失败：$($_.Exception.Message)"
    }
}

$enableButton.Add_Click({
    $answer = [System.Windows.Forms.MessageBox]::Show(
        "这将停止当前回复任务、替换每日计划，并为所有已配置账号开启自动发布回复。是否继续？",
        '确认启用自动回复',
        [System.Windows.Forms.MessageBoxButtons]::YesNo,
        [System.Windows.Forms.MessageBoxIcon]::Warning
    )
    if ($answer -ne [System.Windows.Forms.DialogResult]::Yes) { return }
    try {
        $enableButton.Enabled = $false
        $statusBox.Text = '正在停止当前任务，并保存和安装新计划...'
        [System.Windows.Forms.Application]::DoEvents()
        $stage = '停止当前回复任务'
        $stoppedPids = Stop-ActiveReplyRun
        $stage = '保存计划配置'
        Save-Schedule $startBox.Text.Trim() $endBox.Text.Trim() ([int]$minBox.Value) ([int]$maxBox.Value)
        $stage = '安装 Hermes Cron 任务'
        $installOutput = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $InstallerPath -RegisterCron 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0) { throw "Cron 安装失败：$($installOutput.Trim())" }
        $stage = '检查 Hermes Gateway'
        $gatewayResult = Install-GatewayTask
        Start-Sleep -Seconds 2
        & $refresh
        $statusBox.Text = "Gateway：$gatewayResult`r`n已停止的旧进程 ID：$(if ($stoppedPids.Count) { $stoppedPids -join ', ' } else { '无' })`r`n`r`n$($statusBox.Text)"
        [System.Windows.Forms.MessageBox]::Show('自动回复计划已保存并启用。', '操作完成') | Out-Null
    } catch {
        $details = $_ | Out-String
        $message = "在[$stage]时失败：$($_.Exception.Message)"
        $statusBox.Text = "$message`r`n`r`n$details"
        [System.Windows.Forms.MessageBox]::Show($message, '安装失败', 'OK', 'Error') | Out-Null
    } finally {
        $enableButton.Enabled = $true
    }
})

$refreshButton.Add_Click($refresh)
$logsButton.Add_Click({ Start-Process explorer.exe -ArgumentList $RuntimePath })
$form.Add_Shown($refresh)
[void]$form.ShowDialog()
