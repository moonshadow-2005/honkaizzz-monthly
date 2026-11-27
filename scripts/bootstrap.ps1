#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$ProgressPreference = 'SilentlyContinue'
$ProjectRoot = Split-Path $PSScriptRoot
$RuntimeDir = Join-Path $ProjectRoot '.runtime'
$CacheDir = Join-Path $RuntimeDir 'downloads'
$PythonExe = Join-Path $RuntimeDir 'python.exe'
$SiteDir = Join-Path $RuntimeDir 'site-packages'
$LockFile = Join-Path $ProjectRoot 'requirements-windows.lock'
$StateFile = Join-Path $RuntimeDir 'bootstrap-state.json'

function Invoke-ProjectPython([string[]]$PythonArguments) {
    # Start-Process also waits reliably when launched through Windows/WSL interop.
    $QuotedArguments = foreach ($Argument in $PythonArguments) {
        '"' + ($Argument -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
    }
    $Process = Start-Process -FilePath $PythonExe -ArgumentList ($QuotedArguments -join ' ') -WorkingDirectory $ProjectRoot -NoNewWindow -Wait -PassThru
    return $Process.ExitCode
}

function Get-CheckedFile($Url, $Destination, $ExpectedHash) {
    if (Test-Path -LiteralPath $Destination) {
        if ((Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash.ToLowerInvariant() -eq $ExpectedHash) { return }
        Remove-Item -LiteralPath $Destination -Force
    }
    $Download = $Destination + '.downloading'
    Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $Download
    if ((Get-FileHash -LiteralPath $Download -Algorithm SHA256).Hash.ToLowerInvariant() -ne $ExpectedHash) {
        Remove-Item -LiteralPath $Download -Force
        throw '下载文件校验失败，请检查网络后重试。'
    }
    Move-Item -LiteralPath $Download -Destination $Destination -Force
}

try {
    if (-not [Environment]::Is64BitOperatingSystem) { throw '一键入口需要64位Windows。' }
    Set-Location -LiteralPath $ProjectRoot
    $DownloadLock = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'bootstrap-lock.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    New-Item -ItemType Directory -Path $RuntimeDir, $CacheDir, $SiteDir -Force | Out-Null
    $Version = $DownloadLock.python.python_version
    $VersionParts = $Version.Split('.')
    $PythonTag = 'python' + $VersionParts[0] + $VersionParts[1]
    $ExpectedState = [ordered]@{python=$Version; dependencies=(Get-FileHash -LiteralPath $LockFile -Algorithm SHA256).Hash}
    $NeedsSetup = $true
    if ((Test-Path -LiteralPath $PythonExe) -and (Test-Path -LiteralPath $StateFile)) {
        $Current = Get-Content -LiteralPath $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($Current.python -eq $Version -and $Current.dependencies -eq $ExpectedState.dependencies) { $NeedsSetup = $false }
    }
    if ($NeedsSetup) {
        Write-Host '首次启动：准备本项目专用的Python环境，完成后无需重复安装。'
        $RuntimeZip = Join-Path $CacheDir ('python-' + $Version + '-embed-amd64.zip')
        Get-CheckedFile $DownloadLock.python.source $RuntimeZip $DownloadLock.python.sha256
        Expand-Archive -LiteralPath $RuntimeZip -DestinationPath $RuntimeDir -Force
        $PathConfig = @("$PythonTag.zip", '.', 'site-packages', '../src', 'import site')
        [IO.File]::WriteAllLines((Join-Path $RuntimeDir ($PythonTag + '._pth')), $PathConfig, [Text.Encoding]::ASCII)
        $PipZip = Join-Path $CacheDir 'pip.zip'
        Get-CheckedFile $DownloadLock.pip.source $PipZip $DownloadLock.pip.sha256
        Expand-Archive -LiteralPath $PipZip -DestinationPath $SiteDir -Force
        Write-Host '安装并校验运行依赖……'
        $InstallCode = Invoke-ProjectPython @('-B', '-m', 'pip', 'install', '--disable-pip-version-check', '--no-warn-script-location', '--require-hashes', '--no-deps', '-r', $LockFile)
        if ($InstallCode -ne 0) { throw '依赖安装失败；检查网络后重新双击即可重试。' }
        $ExpectedState | ConvertTo-Json | Set-Content -LiteralPath $StateFile -Encoding UTF8
    }
    $RunCode = Invoke-ProjectPython (@('-B', '-m', 'ledger_tool') + $args)
    exit $RunCode
} catch {
    Write-Host ('启动未完成：' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
