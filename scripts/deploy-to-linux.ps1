<#
.SYNOPSIS
  把本项目部署到 Linux 服务器。

.EXAMPLE
  .\scripts\deploy-to-linux.ps1 -Server user@1.2.3.4
  .\scripts\deploy-to-linux.ps1 -Server user@1.2.3.4 -SyncDb -InstallService -Start
  .\scripts\deploy-to-linux.ps1 -Server user@1.2.3.4 -IdentityFile C:\Users\me\.ssh\id_rsa
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Server,

    [string]$RemoteDir = "/opt/ashare-quant",

    [string]$IdentityFile = "",

    [switch]$SyncDb,

    [switch]$InstallService,

    [switch]$Start,

    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectRoot

function Assert-Command([string]$Name) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "未找到命令: $Name。请先安装 OpenSSH 客户端 (Windows 可选功能)。"
    }
}

Assert-Command ssh
Assert-Command scp

$sshArgs = @()
if ($IdentityFile) {
    if (-not (Test-Path -LiteralPath $IdentityFile)) {
        throw "密钥不存在: $IdentityFile"
    }
    $sshArgs += @("-i", $IdentityFile)
}
$sshArgs += @("-o", "StrictHostKeyChecking=accept-new")

function Invoke-Ssh([string]$RemoteCommand) {
    & ssh @sshArgs $Server $RemoteCommand
    if ($LASTEXITCODE -ne 0) {
        throw "SSH 命令失败 ($LASTEXITCODE): $RemoteCommand"
    }
}

Write-Host "==> 目标: $Server : $RemoteDir"
Write-Host "==> 本地: $ProjectRoot"

# 远程建目录
Invoke-Ssh "mkdir -p '$RemoteDir' '$RemoteDir/reports' '$RemoteDir/deploy/linux' '$RemoteDir/src' '$RemoteDir/scripts' '$RemoteDir/td9' '$RemoteDir/docs' '$RemoteDir/tests'"

# 打包代码 (排除大文件/虚拟环境/缓存)
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$archive = Join-Path $env:TEMP "ashare-quant-deploy-$stamp.tar"
$remoteArchive = "/tmp/ashare-quant-deploy-$stamp.tar"

Write-Host "==> 打包代码 -> $archive"
$tarExcludes = @(
    "--exclude=.git",
    "--exclude=.venv",
    "--exclude=venv",
    "--exclude=__pycache__",
    "--exclude=*.pyc",
    "--exclude=.pytest_cache",
    "--exclude=.ruff_cache",
    "--exclude=.mypy_cache",
    "--exclude=reports",
    "--exclude=a_stock.db",
    "--exclude=a_stock.db-wal",
    "--exclude=a_stock.db-shm",
    "--exclude=*.db",
    "--exclude=*.db-wal",
    "--exclude=*.db-shm",
    "--exclude=*.xlsx",
    "--exclude=*.png",
    "--exclude=.env",
    "--exclude=ai_config.json",
    "--exclude=tickflow_key.txt",
    "--exclude=.agents",
    "--exclude=.claude",
    "--exclude=.qoder"
)

& tar -cf $archive @tarExcludes -C $ProjectRoot .
if ($LASTEXITCODE -ne 0) { throw "打包失败" }

Write-Host "==> 上传代码包"
& scp @sshArgs $archive "${Server}:$remoteArchive"
if ($LASTEXITCODE -ne 0) { throw "scp 上传代码失败" }

Write-Host "==> 远端解压"
Invoke-Ssh "tar -xf '$remoteArchive' -C '$RemoteDir' && rm -f '$remoteArchive'"
Remove-Item -Force $archive -ErrorAction SilentlyContinue

foreach ($cfg in @("p5_settings.json", "ai_config.json", "tickflow_key.txt")) {
    $local = Join-Path $ProjectRoot $cfg
    if (Test-Path -LiteralPath $local) {
        Write-Host "==> 同步 $cfg"
        & scp @sshArgs $local "${Server}:$RemoteDir/$cfg"
        if ($LASTEXITCODE -ne 0) { throw "scp $cfg 失败" }
    }
}

if ($SyncDb) {
    $db = Join-Path $ProjectRoot "a_stock.db"
    if (-not (Test-Path -LiteralPath $db)) {
        throw "本地没有 a_stock.db, 无法同步"
    }
    $sizeGb = [math]::Round((Get-Item $db).Length / 1GB, 2)
    Write-Host "==> 同步数据库 a_stock.db (~${sizeGb} GB), 可能较久..."
    $hasRsync = Get-Command rsync -ErrorAction SilentlyContinue
    if ($hasRsync) {
        $rsyncSsh = "ssh " + ($sshArgs -join " ")
        & rsync -avh --progress -e $rsyncSsh $db "${Server}:$RemoteDir/a_stock.db"
        if ($LASTEXITCODE -ne 0) { throw "rsync 数据库失败" }
    }
    else {
        & scp @sshArgs $db "${Server}:$RemoteDir/a_stock.db"
        if ($LASTEXITCODE -ne 0) { throw "scp 数据库失败" }
    }
}

if (-not $SkipInstall) {
    Write-Host "==> 远端安装依赖"
    Invoke-Ssh "cd '$RemoteDir' && sed -i 's/\r$//' deploy/linux/*.sh && chmod +x deploy/linux/*.sh && bash deploy/linux/install.sh"
}

if ($InstallService) {
    Write-Host "==> 安装 systemd 服务"
    Invoke-Ssh "cd '$RemoteDir' && sudo bash deploy/linux/install-service.sh"
}

if ($Start) {
    Write-Host "==> 启动服务"
    Invoke-Ssh "sudo systemctl restart ashare-quant && sudo systemctl --no-pager --full status ashare-quant | head -n 30"
}

Write-Host ""
Write-Host "部署完成。"
Write-Host "访问: http://<服务器IP>:5000"
Write-Host "日志: ssh $Server 'sudo journalctl -u ashare-quant -f'"
