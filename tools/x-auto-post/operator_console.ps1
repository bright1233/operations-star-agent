param()

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$ConfigDir = Join-Path $Root 'config'
$RolesPath = Join-Path $ConfigDir 'roles.json'
$SettingsPath = Join-Path $ConfigDir 'settings.json'
$RegionsPath = Join-Path $ConfigDir 'region_windows.json'
$RuntimeDir = Join-Path $Root 'runtime'
$CronRuntimeDir = Join-Path $RuntimeDir 'cron'
$Python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
$script:LoadingRoleSettings = $false
$script:WindowDirty = $false
$script:LoadedRoleId = ''
$script:RefreshingGrid = $false

function Read-JsonFile([string]$Path, $Default) {
    if (-not (Test-Path -LiteralPath $Path)) { return $Default }
    return Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Write-JsonFile([string]$Path, $Value) {
    $temp = "$Path.tmp"
    $Value | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $temp -Encoding UTF8
    Move-Item -LiteralPath $temp -Destination $Path -Force
}

function Get-RunnerProcess {
    $pidPath = Join-Path $CronRuntimeDir 'runner.pid'
    if (-not (Test-Path -LiteralPath $pidPath)) { return $null }
    $rawPid = (Get-Content -LiteralPath $pidPath -Raw -Encoding UTF8).Trim()
    if ($rawPid -notmatch '^\d+$') { return $null }
    $process = Get-Process -Id ([int]$rawPid) -ErrorAction SilentlyContinue
    if (-not $process) { Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue }
    return $process
}

function Get-LatestActionableTask([string]$roleId) {
    $tasks = @(Read-JsonFile (Join-Path $RuntimeDir 'tasks.json') @())
    return $tasks | Where-Object { [string]$_.roleId -eq $roleId -and $_.status -in @('failed','needs_review','scheduled','retry_scheduled') } | Sort-Object { $_.updatedAt } -Descending | Select-Object -First 1
}

function Get-ReviewTask([string]$roleId) {
    $tasks = @(Read-JsonFile (Join-Path $RuntimeDir 'tasks.json') @())
    return $tasks | Where-Object { [string]$_.roleId -eq $roleId -and $_.status -eq 'needs_review' } | Sort-Object { $_.updatedAt } -Descending | Select-Object -First 1
}

function Get-RoleWindow($role, $regions) {
    $region = [string]$role.region
    $config = $regions.regions.$region
    if ($role.postWindow) { return "$($role.postWindow.start)-$($role.postWindow.end)" }
    if ($config) { return "$($config.postWindow.start)-$($config.postWindow.end)" }
    return '未配置'
}

function Get-RecommendedWindow($role, $regions) {
    $config = $regions.regions.([string]$role.region)
    if ($config -and $config.recommendedPostWindow) { return "$($config.recommendedPostWindow.start)-$($config.recommendedPostWindow.end)" }
    return '未配置'
}

function Get-WindowsTimeZoneId([string]$ianaTimeZone) {
    $map = @{ 'America/New_York' = 'Eastern Standard Time'; 'Asia/Tokyo' = 'Tokyo Standard Time'; 'Asia/Shanghai' = 'China Standard Time' }
    if ($map.ContainsKey($ianaTimeZone)) { return $map[$ianaTimeZone] }
    return $ianaTimeZone
}

function Get-RoleTimeZone([string]$ianaTimeZone) {
    return [System.TimeZoneInfo]::FindSystemTimeZoneById((Get-WindowsTimeZoneId $ianaTimeZone))
}

function Format-RoleTaskTime($value, [string]$ianaTimeZone) {
    if (-not $value) { return '' }
    try {
        $timeZone = Get-RoleTimeZone $ianaTimeZone
        $instant = [datetimeoffset]::Parse([string]$value)
        return [System.TimeZoneInfo]::ConvertTime($instant, $timeZone).ToString('MM-dd HH:mm')
    } catch { return [string]$value }
}

function Get-NextSuggestedTime([string]$ianaTimeZone, $window) {
    if (-not $window -or -not $window.start) { return '未配置' }
    try {
        $timeZone = Get-RoleTimeZone $ianaTimeZone
        $now = [System.TimeZoneInfo]::ConvertTime([datetimeoffset]::Now, $timeZone).DateTime
        $start = [datetime]::ParseExact([string]$window.start, 'HH:mm', $null)
        $candidate = [datetime]::new($now.Year, $now.Month, $now.Day, $start.Hour, $start.Minute, 0)
        if ($candidate -le $now) { $candidate = $candidate.AddDays(1) }
        return $candidate.ToString('MM-dd HH:mm')
    } catch { return [string]$window.start }
}

function Get-RoleOverview {
    $roles = (Read-JsonFile $RolesPath ([pscustomobject]@{ roles = @() })).roles
    $regions = Read-JsonFile $RegionsPath ([pscustomobject]@{ regions = @{} })
    $tasks = @(Read-JsonFile (Join-Path $RuntimeDir 'tasks.json') @())
    $rows = [System.Collections.Generic.List[object]]::new()
    foreach ($role in @($roles)) {
        $roleTasks = @($tasks | Where-Object { [string]$_.roleId -eq [string]$role.roleId })
        $last = $roleTasks | Sort-Object { $_.updatedAt } -Descending | Select-Object -First 1
        $lastPublished = $roleTasks | Where-Object { $_.status -eq 'published' } | Sort-Object { $_.updatedAt } -Descending | Select-Object -First 1
        $pendingTask = $roleTasks | Where-Object { $_.status -in @('scheduled', 'browser_starting', 'uploading', 'publishing') } | Sort-Object { $_.scheduledAt } | Select-Object -First 1
        $todayCount = @($roleTasks | Where-Object { $_.status -eq 'published' -and $_.updatedAt -and ([datetimeoffset]::Parse([string]$_.updatedAt).LocalDateTime.Date -eq (Get-Date).Date) }).Count
        $settings = Read-JsonFile $SettingsPath ([pscustomobject]@{})
        $scheduleTimeZone = if ($settings.scheduleTimezone) { [string]$settings.scheduleTimezone } else { 'Asia/Shanghai' }
        $regionConfig = $regions.regions.([string]$role.region)
        $timeZoneName = if ($role.timezone) { [string]$role.timezone } elseif ($regionConfig) { [string]$regionConfig.timezone } else { '未配置' }
        $roleWindow = if ($role.postWindow) { $role.postWindow } elseif ($regionConfig) { $regionConfig.postWindow } else { $null }
        $enabledText = if ([bool]$role.enabled) { '启用' } else { '停用' }
        $latestText = if ($lastPublished) { [datetimeoffset]::Parse([string]$lastPublished.updatedAt).LocalDateTime.ToString('MM-dd HH:mm') } else { '无' }
        $recommendedWindow = if ($regionConfig) { $regionConfig.recommendedPostWindow } else { $null }
        $recommendedText = if ($recommendedWindow) { Get-RecommendedWindow $role $regions } else { '未配置' }
        $actualText = Get-RoleWindow $role $regions
        $nextWindowText = Get-NextSuggestedTime $scheduleTimeZone $roleWindow
        $statusText = if ($last) { [string]$last.status } else { '无' }
        if ($pendingTask) { $executionText = "待执行 $(Format-RoleTaskTime $pendingTask.scheduledAt $scheduleTimeZone)" }
        elseif ($todayCount -ge [int]$role.dailyPostLimit) { $executionText = '今日上限已达' }
        else { $executionText = "下次窗口 $nextWindowText" }
        $rows.Add([pscustomobject]@{
            RoleId = [string]$role.roleId
            Role = [string]$role.roleName
            Enabled = $enabledText
            Account = [string]$role.xAccount
            ProfileId = [string]$role.bitBrowserProfileId
            Region = [string]$role.region
            Recommended = $recommendedText
            TimeZone = $timeZoneName
            Actual = $actualText
            Execution = $executionText
            Today = "$todayCount/$([int]$role.dailyPostLimit)"
            Latest = $latestText
            Status = $statusText
        })
    }
    return $rows
}

function Get-StatusText {
    $lines = [System.Collections.Generic.List[string]]::new()
    $settings = Read-JsonFile $SettingsPath ([pscustomobject]@{})
    $runner = Get-RunnerProcess
    $lastRun = Read-JsonFile (Join-Path $CronRuntimeDir 'last_run.json') $null
    $cronStatus = Read-JsonFile (Join-Path $CronRuntimeDir 'cron_status.json') $null

    $lines.Add("文案：AI 自动生成（$($settings.copyMode)）")
    $lines.Add("发布规则：每角色每个北京时间窗口 $($settings.cronPostsPerWindow) 条")
    $modeText = if ($settings.dryRun) { 'Dry-run（不发布）' } else { 'Live（真实发布）' }
    $lines.Add("发布模式：$modeText")
    $lines.Add('自动调度：请在运营星 Web 任务中心管理')
    $runnerText = if ($runner) { "运行中（PID $($runner.Id)）" } else { '无' }
    $lines.Add("后台任务：$runnerText")
    if ($cronStatus) { $lines.Add("启动器：$($cronStatus.action)，时间=$($cronStatus.timestamp)") }
    if ($lastRun) { $lines.Add("最近调度：$($lastRun.timestamp)，执行任务=$(@($lastRun.started).Count)") }
    $alerts = @((Read-JsonFile (Join-Path $RuntimeDir 'alerts.json') @()) | Where-Object { -not $_.resolvedAt })
    if ($alerts.Count) { $lines.Add("待处理告警：$($alerts.Count) 条；最近：$($alerts[-1].message)") } else { $lines.Add('待处理告警：无') }
    try {
        $body = @{ page = 0; pageSize = 100 } | ConvertTo-Json -Compress
        $response = Invoke-RestMethod -Uri 'http://127.0.0.1:54345/browser/list' -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 5
        $lines.Add("比特浏览器：已连接，Profile=$($response.data.totalNum)")
    } catch { $lines.Add('比特浏览器：未连接') }
    return $lines -join [Environment]::NewLine
}

function Toggle-SelectedRole([string]$roleId) {
    $data = Read-JsonFile $RolesPath ([pscustomobject]@{ roles = @() })
    $role = @($data.roles | Where-Object { [string]$_.roleId -eq $roleId }) | Select-Object -First 1
    if (-not $role) { throw "未找到角色：$roleId" }
    $role.enabled = -not [bool]$role.enabled
    Write-JsonFile $RolesPath $data
    return [bool]$role.enabled
}

function Save-RoleWindow([string]$roleId, [string]$start, [string]$end) {
    if ($start -notmatch '^(?:[01]?\d|2[0-3]):[0-5]\d$' -or $end -notmatch '^(?:[01]?\d|2[0-3]):[0-5]\d$') {
        throw '时间格式应为 HH:mm，例如 23:00 或 07:00。'
    }
    $data = Read-JsonFile $RolesPath ([pscustomobject]@{ roles = @() })
    $role = @($data.roles | Where-Object { [string]$_.roleId -eq $roleId }) | Select-Object -First 1
    if (-not $role) { throw "未找到角色：$roleId" }
    $startParts = $start.Split(':'); $endParts = $end.Split(':')
    $postWindow = [pscustomobject]@{
        start = '{0:D2}:{1:D2}' -f [int]$startParts[0], [int]$startParts[1]
        end = '{0:D2}:{1:D2}' -f [int]$endParts[0], [int]$endParts[1]
    }
    $role | Add-Member -NotePropertyName 'postWindow' -NotePropertyValue $postWindow -Force
    Write-JsonFile $RolesPath $data
}

function Load-SelectedRoleSettings([string]$roleId) {
    $roles = (Read-JsonFile $RolesPath ([pscustomobject]@{ roles = @() })).roles
    $role = @($roles | Where-Object { [string]$_.roleId -eq $roleId }) | Select-Object -First 1
    if (-not $role) { return }
    $script:LoadingRoleSettings = $true
    try {
        $regions = Read-JsonFile $RegionsPath ([pscustomobject]@{ regions = @{} })
        $regionBox.Text = [string]$role.region
        $defaultWindow = $regions.regions.([string]$role.region).postWindow
        $window = if ($role.postWindow) { $role.postWindow } else { $defaultWindow }
        $windowStartBox.Text = [string]$window.start
        $windowEndBox.Text = [string]$window.end
        $selectedRoleInfo.Text = "所选账号：$($role.roleName)  ($($role.xAccount))    Profile ID：$($role.bitBrowserProfileId)"
    } finally {
        $script:LoadingRoleSettings = $false
    }
    $script:LoadedRoleId = $roleId
    $script:WindowDirty = $false
}

function Update-WindowPreview {
    if ($script:LoadingRoleSettings) { return }
    $script:WindowDirty = $true
    if ($grid.SelectedRows.Count -ne 1) { return }
    $start = $windowStartBox.Text.Trim()
    $end = $windowEndBox.Text.Trim()
    if ($start -match '^(?:[01]?\d|2[0-3]):[0-5]\d$' -and $end -match '^(?:[01]?\d|2[0-3]):[0-5]\d$') {
        $grid.SelectedRows[0].Cells['actual'].Value = "$start-$end（未保存）"
    }
}

function Save-PostingLimits([int]$dailyLimit, [int]$maxAttempts, [int]$uploadTimeout) {
    $settings = Read-JsonFile $SettingsPath ([pscustomobject]@{})
    $settings.dailyPostLimit = $dailyLimit
    $settings.maxPublishAttempts = $maxAttempts
    $settings.mediaUploadTimeoutSeconds = $uploadTimeout
    Write-JsonFile $SettingsPath $settings

    # Keep the role-level cap aligned with the shared cap selected in this console.
    $roles = Read-JsonFile $RolesPath ([pscustomobject]@{ roles = @() })
    foreach ($role in @($roles.roles)) { $role.dailyPostLimit = $dailyLimit }
    Write-JsonFile $RolesPath $roles
}

$form = New-Object System.Windows.Forms.Form
$form.Text = '自动发帖控制台'
$form.Size = New-Object System.Drawing.Size(1360, 880)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)
$form.BackColor = [System.Drawing.Color]::FromArgb(245, 247, 250)

function Set-ButtonStyle($button, [bool]$primary = $false, [bool]$danger = $false) {
    $button.FlatStyle = 'Flat'
    $button.FlatAppearance.BorderSize = 0
    $button.Cursor = [System.Windows.Forms.Cursors]::Hand
    if ($danger) {
        $button.BackColor = [System.Drawing.Color]::FromArgb(254, 242, 242)
        $button.ForeColor = [System.Drawing.Color]::FromArgb(185, 28, 28)
        $button.FlatAppearance.MouseOverBackColor = [System.Drawing.Color]::FromArgb(254, 226, 226)
    } elseif ($primary) {
        $button.BackColor = [System.Drawing.Color]::FromArgb(37, 99, 235)
        $button.ForeColor = [System.Drawing.Color]::White
        $button.FlatAppearance.MouseOverBackColor = [System.Drawing.Color]::FromArgb(29, 78, 216)
    } else {
        $button.BackColor = [System.Drawing.Color]::White
        $button.ForeColor = [System.Drawing.Color]::FromArgb(30, 41, 59)
        $button.FlatAppearance.MouseOverBackColor = [System.Drawing.Color]::FromArgb(239, 246, 255)
    }
}

function Add-Label([string]$text, [int]$x, [int]$y) {
    $label = New-Object System.Windows.Forms.Label
    $label.Text = $text; $label.Location = New-Object System.Drawing.Point($x, $y); $label.AutoSize = $true
    $label.ForeColor = [System.Drawing.Color]::FromArgb(51, 65, 85)
    $form.Controls.Add($label)
}

$header = New-Object System.Windows.Forms.Panel
$header.Location = New-Object System.Drawing.Point(0, 0); $header.Size = New-Object System.Drawing.Size(1360, 56)
$header.BackColor = [System.Drawing.Color]::FromArgb(15, 23, 42)
$form.Controls.Add($header)
$title = New-Object System.Windows.Forms.Label
$title.Text = '自动发帖控制台'; $title.Location = New-Object System.Drawing.Point(24, 13); $title.AutoSize = $true
$title.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 14, [System.Drawing.FontStyle]::Bold); $title.ForeColor = [System.Drawing.Color]::White
$header.Controls.Add($title)
$subtitle = New-Object System.Windows.Forms.Label
$subtitle.Text = '角色发布、窗口与运行状态'; $subtitle.Location = New-Object System.Drawing.Point(175, 19); $subtitle.AutoSize = $true
$subtitle.ForeColor = [System.Drawing.Color]::FromArgb(186, 201, 224)
$header.Controls.Add($subtitle)
$modeBadge = New-Object System.Windows.Forms.Label
$modeBadge.Location = New-Object System.Drawing.Point(1155, 14); $modeBadge.Size = New-Object System.Drawing.Size(160, 28)
$modeBadge.TextAlign = 'MiddleCenter'; $modeBadge.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9, [System.Drawing.FontStyle]::Bold)
$header.Controls.Add($modeBadge)

$overviewPanel = New-Object System.Windows.Forms.Panel
$overviewPanel.Location = New-Object System.Drawing.Point(24, 72); $overviewPanel.Size = New-Object System.Drawing.Size(1286, 82)
$overviewPanel.BackColor = [System.Drawing.Color]::White; $overviewPanel.BorderStyle = 'FixedSingle'
$form.Controls.Add($overviewPanel)
Add-Label '发帖模式' 44 84
$modeBox = New-Object System.Windows.Forms.ComboBox
$modeBox.Location = New-Object System.Drawing.Point(44, 108); $modeBox.Size = New-Object System.Drawing.Size(220, 28)
$modeBox.DropDownStyle = 'DropDownList'
[void]$modeBox.Items.Add('Dry-run（上传但不发布）'); [void]$modeBox.Items.Add('Live（真实发布）')
$form.Controls.Add($modeBox)

Add-Label '检查频率' 290 84
$frequencyLabel = New-Object System.Windows.Forms.Label
$frequencyLabel.Text = '每 5 分钟；按北京时间窗口判断'
$frequencyLabel.Location = New-Object System.Drawing.Point(290, 108); $frequencyLabel.AutoSize = $true
$form.Controls.Add($frequencyLabel)
$autoRefreshLabel = New-Object System.Windows.Forms.Label
$autoRefreshLabel.Text = '界面每 5 秒自动刷新'
$autoRefreshLabel.Location = New-Object System.Drawing.Point(290, 130); $autoRefreshLabel.AutoSize = $true
$form.Controls.Add($autoRefreshLabel)

Add-Label '所有角色每日上限' 590 84
$dailyLimitBox = New-Object System.Windows.Forms.NumericUpDown
$dailyLimitBox.Location = New-Object System.Drawing.Point(590, 108); $dailyLimitBox.Size = New-Object System.Drawing.Size(120, 28)
$dailyLimitBox.Minimum = 1; $dailyLimitBox.Maximum = 20; $dailyLimitBox.Value = 1
$form.Controls.Add($dailyLimitBox)
Add-Label '最大自动尝试次数' 735 84
$maxAttemptsBox = New-Object System.Windows.Forms.NumericUpDown
$maxAttemptsBox.Location = New-Object System.Drawing.Point(735, 108); $maxAttemptsBox.Size = New-Object System.Drawing.Size(120, 28)
$maxAttemptsBox.Minimum = 1; $maxAttemptsBox.Maximum = 5; $maxAttemptsBox.Value = 2
$form.Controls.Add($maxAttemptsBox)
Add-Label '上传超时（秒）' 880 84
$uploadTimeoutBox = New-Object System.Windows.Forms.NumericUpDown
$uploadTimeoutBox.Location = New-Object System.Drawing.Point(880, 108); $uploadTimeoutBox.Size = New-Object System.Drawing.Size(120, 28)
$uploadTimeoutBox.Minimum = 30; $uploadTimeoutBox.Maximum = 600; $uploadTimeoutBox.Increment = 30; $uploadTimeoutBox.Value = 120
$form.Controls.Add($uploadTimeoutBox)

$applyButton = New-Object System.Windows.Forms.Button
$applyButton.Text = '保存本地配置'; $applyButton.Location = New-Object System.Drawing.Point(1030, 98); $applyButton.Size = New-Object System.Drawing.Size(250, 38)
Set-ButtonStyle $applyButton $true
$form.Controls.Add($applyButton)

$schedulePanel = New-Object System.Windows.Forms.Panel
$schedulePanel.Location = New-Object System.Drawing.Point(24, 170); $schedulePanel.Size = New-Object System.Drawing.Size(1286, 86)
$schedulePanel.BackColor = [System.Drawing.Color]::White; $schedulePanel.BorderStyle = 'FixedSingle'
$form.Controls.Add($schedulePanel)
$windowLabel = New-Object System.Windows.Forms.Label
$windowLabel.Text = '所选账号发布窗口设置'; $windowLabel.Location = New-Object System.Drawing.Point(44, 181); $windowLabel.AutoSize = $true
$windowLabel.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9, [System.Drawing.FontStyle]::Bold)
$form.Controls.Add($windowLabel)
Add-Label '账号地区' 44 210
$regionBox = New-Object System.Windows.Forms.ComboBox
$regionBox.Location = New-Object System.Drawing.Point(44, 226); $regionBox.Size = New-Object System.Drawing.Size(150, 28)
$regionBox.DropDownStyle = 'DropDownList'
$regionBox.Enabled = $false
$form.Controls.Add($regionBox)
Add-Label '开始时间（北京时间）' 220 210
$windowStartBox = New-Object System.Windows.Forms.TextBox
$windowStartBox.Location = New-Object System.Drawing.Point(220, 226); $windowStartBox.Size = New-Object System.Drawing.Size(170, 28)
$form.Controls.Add($windowStartBox)
Add-Label '结束时间（北京时间）' 416 210
$windowEndBox = New-Object System.Windows.Forms.TextBox
$windowEndBox.Location = New-Object System.Drawing.Point(416, 226); $windowEndBox.Size = New-Object System.Drawing.Size(170, 28)
$form.Controls.Add($windowEndBox)
$saveWindowButton = New-Object System.Windows.Forms.Button
$saveWindowButton.Text = '保存所选账号时间'; $saveWindowButton.Location = New-Object System.Drawing.Point(620, 220); $saveWindowButton.Size = New-Object System.Drawing.Size(170, 34)
Set-ButtonStyle $saveWindowButton
$form.Controls.Add($saveWindowButton)
$selectedRoleInfo = New-Object System.Windows.Forms.Label
$selectedRoleInfo.Text = '请在下方表格中选择一个账号'; $selectedRoleInfo.Location = New-Object System.Drawing.Point(820, 222); $selectedRoleInfo.Size = New-Object System.Drawing.Size(450, 30)
$selectedRoleInfo.ForeColor = [System.Drawing.Color]::FromArgb(30, 64, 175); $selectedRoleInfo.TextAlign = 'MiddleLeft'
$form.Controls.Add($selectedRoleInfo)

$roleLabel = New-Object System.Windows.Forms.Label
$roleLabel.Text = '角色发布概览'; $roleLabel.Location = New-Object System.Drawing.Point(24, 275); $roleLabel.AutoSize = $true
$roleLabel.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 10, [System.Drawing.FontStyle]::Bold)
$form.Controls.Add($roleLabel)

$grid = New-Object System.Windows.Forms.DataGridView
$grid.Location = New-Object System.Drawing.Point(24, 300); $grid.Size = New-Object System.Drawing.Size(1286, 200)
$grid.ReadOnly = $true; $grid.AllowUserToAddRows = $false; $grid.AllowUserToDeleteRows = $false; $grid.AllowUserToResizeRows = $false
$grid.RowHeadersVisible = $false; $grid.SelectionMode = 'FullRowSelect'; $grid.MultiSelect = $false; $grid.AutoSizeColumnsMode = 'None'
$grid.BackgroundColor = [System.Drawing.Color]::White; $grid.BorderStyle = 'FixedSingle'; $grid.CellBorderStyle = 'SingleHorizontal'
$grid.EnableHeadersVisualStyles = $false; $grid.ColumnHeadersDefaultCellStyle.BackColor = [System.Drawing.Color]::FromArgb(30, 41, 59)
$grid.ColumnHeadersDefaultCellStyle.ForeColor = [System.Drawing.Color]::White; $grid.ColumnHeadersDefaultCellStyle.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9, [System.Drawing.FontStyle]::Bold)
$grid.ColumnHeadersHeight = 30; $grid.DefaultCellStyle.SelectionBackColor = [System.Drawing.Color]::FromArgb(219, 234, 254)
$grid.DefaultCellStyle.SelectionForeColor = [System.Drawing.Color]::FromArgb(30, 64, 175); $grid.DefaultCellStyle.BackColor = [System.Drawing.Color]::White
$grid.AlternatingRowsDefaultCellStyle.BackColor = [System.Drawing.Color]::FromArgb(248, 250, 252); $grid.RowTemplate.Height = 32
foreach ($column in @(@('roleId','角色ID',90),@('role','角色',150),@('enabled','状态',80),@('account','X账号',175),@('region','地区',70),@('actual','实际窗口（北京）',130),@('execution','下一次计划（北京）',200),@('today','今日发布',90),@('latest','最近发布',120),@('status','最近任务',150))) {
    $index = $grid.Columns.Add($column[0], $column[1]); $grid.Columns[$index].Width = $column[2]
}
$grid.Add_CellFormatting({
    param($sender, $event)
    if ($event.ColumnIndex -ne $grid.Columns['status'].Index) { return }
    $status = [string]$event.Value
    if ($status -eq 'needs_review') {
        $event.CellStyle.BackColor = [System.Drawing.Color]::FromArgb(254, 243, 199)
        $event.CellStyle.ForeColor = [System.Drawing.Color]::FromArgb(146, 64, 14)
    } elseif ($status -eq 'failed') {
        $event.CellStyle.BackColor = [System.Drawing.Color]::FromArgb(254, 226, 226)
        $event.CellStyle.ForeColor = [System.Drawing.Color]::FromArgb(185, 28, 28)
    } elseif ($status -eq 'published') {
        $event.CellStyle.ForeColor = [System.Drawing.Color]::FromArgb(21, 128, 61)
    }
})
$form.Controls.Add($grid)

$toggleButton = New-Object System.Windows.Forms.Button
$actionLabel = New-Object System.Windows.Forms.Label
$actionLabel.Text = '账号操作'; $actionLabel.Location = New-Object System.Drawing.Point(24, 514); $actionLabel.AutoSize = $true
$actionLabel.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9, [System.Drawing.FontStyle]::Bold); $actionLabel.ForeColor = [System.Drawing.Color]::FromArgb(71, 85, 105)
$form.Controls.Add($actionLabel)
$toggleButton.Text = '启用 / 停用账号'; $toggleButton.Location = New-Object System.Drawing.Point(24, 535); $toggleButton.Size = New-Object System.Drawing.Size(180, 36)
Set-ButtonStyle $toggleButton
$form.Controls.Add($toggleButton)
$checkButton = New-Object System.Windows.Forms.Button
$checkButton.Text = '立即检查窗口'; $checkButton.Location = New-Object System.Drawing.Point(214, 535); $checkButton.Size = New-Object System.Drawing.Size(150, 36)
Set-ButtonStyle $checkButton $true
$form.Controls.Add($checkButton)
$refreshButton = New-Object System.Windows.Forms.Button
$refreshButton.Text = '刷新状态'; $refreshButton.Location = New-Object System.Drawing.Point(374, 535); $refreshButton.Size = New-Object System.Drawing.Size(130, 36)
Set-ButtonStyle $refreshButton
$form.Controls.Add($refreshButton)
$logsButton = New-Object System.Windows.Forms.Button
$logsButton.Text = '打开日志'; $logsButton.Location = New-Object System.Drawing.Point(514, 535); $logsButton.Size = New-Object System.Drawing.Size(130, 36)
Set-ButtonStyle $logsButton
$form.Controls.Add($logsButton)
$openAccountButton = New-Object System.Windows.Forms.Button
$openAccountButton.Text = '打开所选账号主页'; $openAccountButton.Location = New-Object System.Drawing.Point(654, 535); $openAccountButton.Size = New-Object System.Drawing.Size(180, 36)
Set-ButtonStyle $openAccountButton
$form.Controls.Add($openAccountButton)
$taskActionLabel = New-Object System.Windows.Forms.Label
$taskActionLabel.Text = '任务处置'; $taskActionLabel.Location = New-Object System.Drawing.Point(24, 582); $taskActionLabel.AutoSize = $true
$taskActionLabel.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9, [System.Drawing.FontStyle]::Bold); $taskActionLabel.ForeColor = [System.Drawing.Color]::FromArgb(71, 85, 105)
$form.Controls.Add($taskActionLabel)
$stopButton = New-Object System.Windows.Forms.Button
$stopButton.Text = '停止当前后台任务'; $stopButton.Location = New-Object System.Drawing.Point(654, 602); $stopButton.Size = New-Object System.Drawing.Size(180, 36)
Set-ButtonStyle $stopButton $false $true
$form.Controls.Add($stopButton)
$retryTaskButton = New-Object System.Windows.Forms.Button
$retryTaskButton.Text = '重试所选角色任务'; $retryTaskButton.Location = New-Object System.Drawing.Point(214, 602); $retryTaskButton.Size = New-Object System.Drawing.Size(180, 36)
Set-ButtonStyle $retryTaskButton
$form.Controls.Add($retryTaskButton)
$cancelTaskButton = New-Object System.Windows.Forms.Button
$cancelTaskButton.Text = '取消所选角色任务'; $cancelTaskButton.Location = New-Object System.Drawing.Point(404, 602); $cancelTaskButton.Size = New-Object System.Drawing.Size(180, 36)
Set-ButtonStyle $cancelTaskButton $false $true
$form.Controls.Add($cancelTaskButton)
$confirmTaskButton = New-Object System.Windows.Forms.Button
$confirmTaskButton.Text = '确认所选任务已发布'; $confirmTaskButton.Location = New-Object System.Drawing.Point(24, 602); $confirmTaskButton.Size = New-Object System.Drawing.Size(180, 36)
Set-ButtonStyle $confirmTaskButton $true
$form.Controls.Add($confirmTaskButton)

$statusBox = New-Object System.Windows.Forms.TextBox
$statusBox.Location = New-Object System.Drawing.Point(24, 655); $statusBox.Size = New-Object System.Drawing.Size(1286, 165)
$statusBox.Multiline = $true; $statusBox.ReadOnly = $true; $statusBox.ScrollBars = 'Vertical'; $statusBox.BackColor = [System.Drawing.Color]::White
$statusBox.ForeColor = [System.Drawing.Color]::FromArgb(51, 65, 85); $statusBox.BorderStyle = 'FixedSingle'; $statusBox.Font = New-Object System.Drawing.Font('Consolas', 9)
$form.Controls.Add($statusBox)

# These panels are visual backgrounds only; keep all form controls above them.
$overviewPanel.SendToBack()
$schedulePanel.SendToBack()

$refresh = {
    try {
        $settings = Read-JsonFile $SettingsPath ([pscustomobject]@{})
        if (-not $settings.dryRun) {
            $modeBox.SelectedIndex = 1
            $modeBadge.Text = 'LIVE  真实发布'
            $modeBadge.BackColor = [System.Drawing.Color]::FromArgb(127, 29, 29)
            $modeBadge.ForeColor = [System.Drawing.Color]::FromArgb(254, 226, 226)
        } else {
            $modeBox.SelectedIndex = 0
            $modeBadge.Text = 'DRY-RUN  安全预演'
            $modeBadge.BackColor = [System.Drawing.Color]::FromArgb(30, 64, 175)
            $modeBadge.ForeColor = [System.Drawing.Color]::FromArgb(219, 234, 254)
        }
        $dailyLimitBox.Value = [decimal][Math]::Max(1, [Math]::Min(20, [int]$settings.dailyPostLimit))
        $maxAttemptsBox.Value = [decimal][Math]::Max(1, [Math]::Min(5, [int]$settings.maxPublishAttempts))
        $uploadTimeoutBox.Value = [decimal][Math]::Max(30, [Math]::Min(600, [int]$settings.mediaUploadTimeoutSeconds))
        $regions = Read-JsonFile $RegionsPath ([pscustomobject]@{ regions = @{} })
        $selectedRoleId = if ($grid.SelectedRows.Count -eq 1) { [string]$grid.SelectedRows[0].Cells['roleId'].Value } else { '' }
        $regionBox.Items.Clear()
        foreach ($property in $regions.regions.PSObject.Properties) { [void]$regionBox.Items.Add($property.Name) }
        $script:RefreshingGrid = $true
        try {
            $grid.Rows.Clear()
            foreach ($row in Get-RoleOverview) { [void]$grid.Rows.Add($row.RoleId, $row.Role, $row.Enabled, $row.Account, $row.Region, $row.Actual, $row.Execution, $row.Today, $row.Latest, $row.Status) }
            if ($selectedRoleId) {
                foreach ($row in $grid.Rows) { if ([string]$row.Cells['roleId'].Value -eq $selectedRoleId) { $row.Selected = $true; break } }
            }
            if ($grid.SelectedRows.Count -eq 0 -and $grid.Rows.Count -gt 0) { $grid.Rows[0].Selected = $true }
        } finally {
            $script:RefreshingGrid = $false
        }
        if ($grid.SelectedRows.Count -eq 1) {
            $roleId = [string]$grid.SelectedRows[0].Cells['roleId'].Value
            if (-not $script:WindowDirty -or $script:LoadedRoleId -ne $roleId) { Load-SelectedRoleSettings $roleId }
        }
        $statusBox.Text = "$(Get-StatusText)`r`n刷新时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
    } catch { $statusBox.Text = "状态读取失败：$($_.Exception.Message)" }
}

$grid.Add_SelectionChanged({
    try {
        if ($script:RefreshingGrid) { return }
        if ($grid.SelectedRows.Count -eq 1) {
            $roleId = [string]$grid.SelectedRows[0].Cells['roleId'].Value
            if ($script:LoadedRoleId -ne $roleId) {
                Load-SelectedRoleSettings $roleId
                if ($refreshTimer) { $refreshTimer.Start() }
            }
        }
    } catch { }
})
$windowStartBox.Add_TextChanged({ Update-WindowPreview })
$windowEndBox.Add_TextChanged({ Update-WindowPreview })
$windowStartBox.Add_Enter({ if ($refreshTimer) { $refreshTimer.Stop() } })
$windowEndBox.Add_Enter({ if ($refreshTimer) { $refreshTimer.Stop() } })

$saveWindowButton.Add_Click({
    if ($grid.SelectedRows.Count -ne 1) { [System.Windows.Forms.MessageBox]::Show('请先在表格中选择一个账号。', '提示') | Out-Null; return }
    $roleId = [string]$grid.SelectedRows[0].Cells['roleId'].Value
    try {
        Save-RoleWindow $roleId $windowStartBox.Text.Trim() $windowEndBox.Text.Trim()
        $script:WindowDirty = $false
        & $refresh
        $refreshTimer.Start()
        [System.Windows.Forms.MessageBox]::Show("账号 $roleId 的时间已保存。仅该账号的新任务会按新窗口执行。", '完成') | Out-Null
    } catch { [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, '错误', 'OK', 'Error') | Out-Null }
})

$applyButton.Add_Click({
    $live = $modeBox.SelectedIndex -eq 1
    $message = if ($live) { '将保存独立发帖工具的 Live 配置；Web 中的真实任务仍需按审批策略执行。确认保存？' } else { '将保存独立发帖工具的 Dry-run 配置。Web 任务调度由运营星任务中心管理。确认保存？' }
    if ([System.Windows.Forms.MessageBox]::Show($message, '确认应用设置', 'YesNo', 'Warning') -ne [System.Windows.Forms.DialogResult]::Yes) { return }
    try {
        $applyButton.Enabled = $false
        if ($grid.SelectedRows.Count -eq 1) {
            Save-RoleWindow ([string]$grid.SelectedRows[0].Cells['roleId'].Value) $windowStartBox.Text.Trim() $windowEndBox.Text.Trim()
            $script:WindowDirty = $false
        }
        Save-PostingLimits ([int]$dailyLimitBox.Value) ([int]$maxAttemptsBox.Value) ([int]$uploadTimeoutBox.Value)
        $settings = Read-JsonFile $SettingsPath ([pscustomobject]@{})
        $settings.dryRun = -not $live
        Write-JsonFile $SettingsPath $settings
        & $refresh
        $refreshTimer.Start()
        [System.Windows.Forms.MessageBox]::Show('本地配置已保存。任务计划请在运营星 Web 任务中心中管理。', '完成') | Out-Null
    } catch {
        $statusBox.Text = "应用失败：$($_.Exception.Message)"
        [System.Windows.Forms.MessageBox]::Show("应用失败：$($_.Exception.Message)", '错误', 'OK', 'Error') | Out-Null
    } finally { $applyButton.Enabled = $true }
})
$modeBox.Add_SelectedIndexChanged({
    if ($modeBox.SelectedIndex -eq 1) {
        $modeBadge.Text = 'LIVE  待应用'
        $modeBadge.BackColor = [System.Drawing.Color]::FromArgb(127, 29, 29)
        $modeBadge.ForeColor = [System.Drawing.Color]::FromArgb(254, 226, 226)
    } elseif ($modeBox.SelectedIndex -eq 0) {
        $modeBadge.Text = 'DRY-RUN  待应用'
        $modeBadge.BackColor = [System.Drawing.Color]::FromArgb(30, 64, 175)
        $modeBadge.ForeColor = [System.Drawing.Color]::FromArgb(219, 234, 254)
    }
})

$toggleButton.Add_Click({
    if ($grid.SelectedRows.Count -ne 1) { [System.Windows.Forms.MessageBox]::Show('请先选择一个角色。', '提示') | Out-Null; return }
    $roleId = [string]$grid.SelectedRows[0].Cells['roleId'].Value
    try {
        $enabled = Toggle-SelectedRole $roleId
        $enabledText = if ($enabled) { '启用' } else { '停用' }
        & $refresh
        [System.Windows.Forms.MessageBox]::Show("角色 $roleId 已$enabledText。", '完成') | Out-Null
    }
    catch { [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, '错误', 'OK', 'Error') | Out-Null }
})

$checkButton.Add_Click({
    try {
        if (-not $Python) { throw '未找到 Python。' }
        $output = & $Python -m app.cron_runner --check 2>&1 | Out-String
        $statusBox.Text = "窗口检查结果：`r`n$output"
    } catch { $statusBox.Text = "窗口检查失败：$($_.Exception.Message)" }
})
$refreshButton.Add_Click($refresh)
$logsButton.Add_Click({ New-Item -ItemType Directory -Force -Path $CronRuntimeDir | Out-Null; Start-Process explorer.exe -ArgumentList $CronRuntimeDir })
$stopButton.Add_Click({
    $runner = Get-RunnerProcess
    if (-not $runner) { [System.Windows.Forms.MessageBox]::Show('当前没有后台任务。', '提示') | Out-Null; return }
    if ([System.Windows.Forms.MessageBox]::Show("将停止后台任务 PID $($runner.Id)。当前正在发布的任务会中断。是否继续？", '确认停止', 'YesNo', 'Warning') -ne [System.Windows.Forms.DialogResult]::Yes) { return }
    try { Stop-Process -Id $runner.Id -Force; & $refresh } catch { [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, '错误', 'OK', 'Error') | Out-Null }
})
$retryTaskButton.Add_Click({
    if ($grid.SelectedRows.Count -ne 1) { [System.Windows.Forms.MessageBox]::Show('请先选择一个角色。', '提示') | Out-Null; return }
    $task = Get-LatestActionableTask ([string]$grid.SelectedRows[0].Cells['roleId'].Value)
    if (-not $task -or $task.status -notin @('failed','needs_review')) { [System.Windows.Forms.MessageBox]::Show('所选角色没有可手动重试的失败或待复核任务。', '提示') | Out-Null; return }
    if ([System.Windows.Forms.MessageBox]::Show("任务 $($task.taskId) 将重新进入待执行队列。确认已检查过可能重复发布的风险？", '确认重试', 'YesNo', 'Warning') -ne [System.Windows.Forms.DialogResult]::Yes) { return }
    try { $output = & $Python -m app.cli retry --task $task.taskId 2>&1 | Out-String; if ($LASTEXITCODE -ne 0) { throw $output }; & $refresh } catch { [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, '错误', 'OK', 'Error') | Out-Null }
})
$cancelTaskButton.Add_Click({
    if ($grid.SelectedRows.Count -ne 1) { [System.Windows.Forms.MessageBox]::Show('请先选择一个角色。', '提示') | Out-Null; return }
    $task = Get-LatestActionableTask ([string]$grid.SelectedRows[0].Cells['roleId'].Value)
    if (-not $task -or $task.status -notin @('scheduled','retry_scheduled')) { [System.Windows.Forms.MessageBox]::Show('所选角色没有可取消的待执行任务。', '提示') | Out-Null; return }
    try { $output = & $Python -m app.cli cancel --task $task.taskId 2>&1 | Out-String; if ($LASTEXITCODE -ne 0) { throw $output }; & $refresh } catch { [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, '错误', 'OK', 'Error') | Out-Null }
})
$confirmTaskButton.Add_Click({
    if ($grid.SelectedRows.Count -ne 1) { [System.Windows.Forms.MessageBox]::Show('请先选择一个角色。', '提示') | Out-Null; return }
    $task = Get-ReviewTask ([string]$grid.SelectedRows[0].Cells['roleId'].Value)
    if (-not $task) { [System.Windows.Forms.MessageBox]::Show('所选角色没有待人工核实的任务。', '提示') | Out-Null; return }
    $message = "确认已在 X 上核实发布成功？`r`n任务：$($task.taskId)`r`n确认后将计入今日发布上限，且不会重试。"
    if ([System.Windows.Forms.MessageBox]::Show($message, '确认已发布', 'YesNo', 'Warning') -ne [System.Windows.Forms.DialogResult]::Yes) { return }
    try {
        $output = & $Python -m app.cli confirm --task $task.taskId --note 'Confirmed published by operator in console.' 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0) { throw $output }
        & $refresh
    } catch { [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, '错误', 'OK', 'Error') | Out-Null }
})
$openAccountButton.Add_Click({
    if ($grid.SelectedRows.Count -ne 1) { [System.Windows.Forms.MessageBox]::Show('请先选择一个角色。', '提示') | Out-Null; return }
    $account = [string]$grid.SelectedRows[0].Cells['account'].Value
    $handle = $account.Trim().TrimStart('@')
    if (-not $handle) { [System.Windows.Forms.MessageBox]::Show('所选角色没有配置 X 账号。', '提示') | Out-Null; return }
    Start-Process "https://x.com/$handle"
})

$refreshTimer = New-Object System.Windows.Forms.Timer
$refreshTimer.Interval = 5000
$refreshTimer.Add_Tick($refresh)
$form.Add_Shown({ & $refresh; $refreshTimer.Start() })
$form.Add_FormClosed({ $refreshTimer.Stop(); $refreshTimer.Dispose() })
[void]$form.ShowDialog()





