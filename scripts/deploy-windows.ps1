param(
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$archive = Join-Path ([IO.Path]::GetTempPath()) ("xiaosu-migration-" + [guid]::NewGuid().ToString("N") + ".zip")
$serverJob = $null
$tunnelJob = $null
$renderUrl = "https://render.com/deploy?repo=" + [uri]::EscapeDataString("https://github.com/meimeimei666/xiaosu-assistant")

function Stop-JobQuietly($job) {
    if ($job) {
        Stop-Job -Job $job -ErrorAction SilentlyContinue
        Remove-Job -Job $job -Force -ErrorAction SilentlyContinue
    }
}

function Find-FreePort {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = $listener.LocalEndpoint.Port
    $listener.Stop()
    return $port
}

function Wait-ForMigrationUrl($job, $timeoutSeconds) {
    $deadline = (Get-Date).AddSeconds($timeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if ($job.State -eq "Failed" -or $job.State -eq "Stopped") {
            $output = Receive-Job -Job $job -Keep 2>&1 | Out-String
            throw "本机迁移隧道启动失败。$output"
        }
        $output = Receive-Job -Job $job -Keep 2>&1 | Out-String
        $match = [regex]::Match($output, "https://[a-z0-9-]+\.loca\.lt")
        if ($match.Success) {
            return $match.Value
        }
        Start-Sleep -Seconds 2
    }
    throw "等待迁移隧道地址超时。"
}

try {
    Set-Location $repo
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "未找到 uv。请先安装 uv，再重新运行本脚本。"
    }
    $npxCommand = Get-Command npx.cmd -ErrorAction SilentlyContinue
    if (-not $npxCommand) {
        throw "未找到 Node.js / npx。请安装 Node.js LTS 后重新运行本脚本。"
    }
    if (-not (Test-Path ".env")) {
        throw "缺少 .env。请从 .env.example 复制并配置火山方舟与钉钉密钥。"
    }

    $branch = (& git branch --show-current).Trim()
    $dirty = & git status --porcelain
    $head = (& git rev-parse HEAD).Trim()
    $remoteHead = (& git rev-parse origin/main).Trim()
    if ($branch -ne "main" -or $dirty -or $head -ne $remoteHead) {
        throw "请先切到 main，提交所有更改并推送到 GitHub，再运行部署脚本。"
    }

    $python = Join-Path $repo ".venv/Scripts/python.exe"
    if (-not (Test-Path $python)) {
        & uv sync --frozen
        if ($LASTEXITCODE -ne 0) { throw "uv 依赖同步失败。" }
    }
    $python = Join-Path $repo ".venv/Scripts/python.exe"
    $checkConfig = @'
import sys
from dotenv import dotenv_values
values = dotenv_values(".env")
required = ("LLM_API_KEY", "DINGTALK_CLIENT_ID", "DINGTALK_CLIENT_SECRET")
missing = [name for name in required if not values.get(name)]
if missing:
    print("请先在 .env 配置：" + ", ".join(missing))
    sys.exit(1)
if not __import__("pathlib").Path("data/xiaosu.sqlite").is_file():
    print("没有找到本机 SQLite 数据库 data/xiaosu.sqlite。")
    sys.exit(1)
'@
    $checkConfig | & $python -
    if ($LASTEXITCODE -ne 0) { throw "本机配置或数据检查失败。" }

    if (-not $SkipTests) {
        & uv run --frozen pytest -q
        if ($LASTEXITCODE -ne 0) { throw "自动化测试未通过，已停止部署。" }
    }

    & uv run python -m scripts.export_cloud_data $archive
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $archive)) {
        throw "云端数据迁移包生成失败。"
    }
    $token = (& $python -c "import secrets; print(secrets.token_hex(32))").Trim()
    $adminPassword = (& $python -c "import secrets; print(secrets.token_urlsafe(24))").Trim()
    $port = Find-FreePort

    $serverJob = Start-Job -ArgumentList @($repo, $archive, $token, $port) -ScriptBlock {
        param($project, $bundle, $secret, $listenPort)
        Set-Location $project
        $env:XIAOSU_MIGRATION_TOKEN = $secret
        & (Join-Path $project ".venv/Scripts/python.exe") -m scripts.serve_cloud_migration $bundle --port $listenPort
    }
    $deadline = (Get-Date).AddSeconds(20)
    do {
        $ready = Test-NetConnection 127.0.0.1 -Port $port -InformationLevel Quiet
        if (-not $ready) { Start-Sleep -Milliseconds 400 }
    } until ($ready -or (Get-Date) -ge $deadline)
    if (-not $ready) { throw "本机迁移文件服务没有启动。" }

    $tunnelJob = Start-Job -ArgumentList @($npxCommand.Source, $port) -ScriptBlock {
        param($npx, $listenPort)
        & $npx --yes localtunnel --port $listenPort 2>&1
    }
    $tunnelBase = Wait-ForMigrationUrl $tunnelJob 180
    $migrationUrl = "$tunnelBase/migration.zip"
    $probe = Join-Path ([IO.Path]::GetTempPath()) ("xiaosu-probe-" + [guid]::NewGuid().ToString("N") + ".zip")
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $migrationUrl -Headers @{Authorization = "Bearer $token"} -OutFile $probe -TimeoutSec 30 | Out-Null
        & $python -c "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); z.testzip() is None or sys.exit(1)" $probe
        if ($LASTEXITCODE -ne 0) { throw "公网迁移通道返回了无效数据。" }
    }
    finally {
        Remove-Item -LiteralPath $probe -Force -ErrorAction SilentlyContinue
    }

    Write-Host ""
    Write-Host "即将打开 Render Blueprint。Render 会显示常驻服务和持久磁盘费用，请先核对价格再确认创建。"
    Write-Host "在 Blueprint 环境变量表单填写以下敏感配置，值不会写入仓库。"
    Write-Host "LLM_API_KEY、DINGTALK_CLIENT_ID、DINGTALK_CLIENT_SECRET 请从本机 .env 复制。"
    Write-Host "ADMIN_PASSWORD（为云端单独保存）: $adminPassword"
    Write-Host "CLOUD_MIGRATION_URL: $migrationUrl"
    Write-Host "CLOUD_MIGRATION_TOKEN: $token"
    Write-Host "保持此窗口运行，Render 首次启动会通过上述 HTTPS 通道导入数据库和日志。"
    Start-Process $renderUrl

    $serviceUrl = (Read-Host "确认 Render 服务已创建后，输入服务 HTTPS 根地址，例如 https://xiaosu-assistant.onrender.com").TrimEnd("/")
    if ($serviceUrl -notmatch "^https://") { throw "Render 服务地址必须以 https:// 开头。" }
    Write-Host "等待 Render 构建、数据导入和健康检查..."
    $serviceReady = $false
    $deadline = (Get-Date).AddMinutes(45)
    while ((Get-Date) -lt $deadline) {
        try {
            $health = Invoke-WebRequest -UseBasicParsing -Uri "$serviceUrl/healthz" -TimeoutSec 15
            if ($health.StatusCode -eq 200 -and $health.Content -match '"status"\s*:\s*"ok"') {
                $serviceReady = $true
                break
            }
        }
        catch {}
        Start-Sleep -Seconds 12
    }
    if (-not $serviceReady) { throw "45 分钟内没有等到 Render 健康检查成功。可查看 Render 部署日志后重新运行脚本。" }

    $securePassword = Read-Host "输入刚设置的 Render ADMIN_PASSWORD 以验证后台登录" -AsSecureString
    $passwordPtr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
    try {
        $plainPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordPtr)
        $basic = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("admin:$plainPassword"))
        $page = Invoke-WebRequest -UseBasicParsing -Uri "$serviceUrl/chat" -Headers @{Authorization = "Basic $basic"} -TimeoutSec 30
        if ($page.StatusCode -ne 200) { throw "云端管理员登录检查失败。" }
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordPtr)
        $plainPassword = $null
        $basic = $null
    }

    Write-Host ""
    Write-Host "云端服务已通过健康检查与管理员登录检查：$serviceUrl/chat"
    Write-Host "请在 Render 环境变量中删除 CLOUD_MIGRATION_URL 和 CLOUD_MIGRATION_TOKEN。持久盘中的导入标记会阻止重复导入。"
    Write-Host "切换钉钉前，确认云端使用已验证的公开卡片模板，并停止本机服务以避免两个 Stream 实例同时连接。"
    Read-Host "按 Enter 关闭本次迁移通道并删除本机临时迁移包"
}
finally {
    Stop-JobQuietly $tunnelJob
    Stop-JobQuietly $serverJob
    Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
}
