<#
.SYNOPSIS
一键创建 YTDL 运行环境（venv + yt-dlp + imageio-ffmpeg），并运行环境体检。

.DESCRIPTION
- 虚拟环境固定放在状态目录下的 venv（默认 ~/.ytdl/venv，可用 YTDL_HOME 覆盖）。
- 先尝试默认 PyPI 源，失败后自动回退清华镜像。
- 安装完成后运行 `python -m ytdl doctor` 验证。

.PARAMETER Python
用于创建 venv 的 python.exe；省略时使用 PATH 中的 python / python3。

.PARAMETER IndexUrl
指定 pip 源；指定后不再尝试默认源与清华镜像。

.PARAMETER Force
删除并重建已有 venv（会清空该 venv 内安装的包，不影响下载文件与状态库）。

.EXAMPLE
pwsh -NoProfile -File scripts/setup_env.ps1

.EXAMPLE
pwsh -NoProfile -File scripts/setup_env.ps1 -IndexUrl https://pypi.tuna.tsinghua.edu.cn/simple
#>
[CmdletBinding()]
param(
    [string]$Python = '',
    [string]$IndexUrl = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $RepoRoot

# Python 输出的中文按 UTF-8 显示，避免控制台乱码。
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
    $env:PYTHONIOENCODING = 'utf-8'
} catch {
    # 某些宿主不支持改编码，忽略即可。
}

function Get-StateDir {
    <# 状态目录：优先 YTDL_HOME，未设置时为用户主目录下的 .ytdl。 #>
    $override = [Environment]::GetEnvironmentVariable('YTDL_HOME')
    if (-not [string]::IsNullOrWhiteSpace($override)) {
        return [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($override))
    }
    $userProfile = [Environment]::GetFolderPath('UserProfile')
    return (Join-Path $userProfile '.ytdl')
}

function Resolve-Python {
    <# 确认可用的 python 解释器，返回完整路径。 #>
    param([string]$Requested)

    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        if (-not (Test-Path -LiteralPath $Requested -PathType Leaf)) {
            throw "指定的 python 不存在：$Requested"
        }
        return (Resolve-Path -LiteralPath $Requested).Path
    }

    foreach ($name in @('python', 'python3')) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command) {
            return $command.Source
        }
    }
    throw '未找到 python。请先安装 Python 3.11 及以上版本并加入 PATH，或用 -Python 指定 python.exe。'
}

function Test-PythonVersion {
    <# 版本过低直接给出中文提示，避免创建 venv 后才失败。 #>
    param([string]$Exe)
    $ok = & $Exe -c "import sys; print(1 if sys.version_info >= (3, 10) else 0)" 2>$null
    return ($LASTEXITCODE -eq 0 -and "$ok".Trim() -eq '1')
}

$basePython = Resolve-Python -Requested $Python
if (-not (Test-PythonVersion -Exe $basePython)) {
    throw "Python 版本过低或无法运行：$basePython（需要 3.10 及以上）。"
}
Write-Host "使用 Python：$basePython"

$isWindowsPlatform = ($env:OS -eq 'Windows_NT')

$stateDir = Get-StateDir
$venvDir = Join-Path $stateDir 'venv'
$venvPython = Join-Path $venvDir 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython) -and -not $isWindowsPlatform) {
    # 非 Windows 平台的 venv 布局，便于在类 Unix 环境自检。
    $venvPython = Join-Path $venvDir 'bin/python'
}

if ($Force -and (Test-Path -LiteralPath $venvDir)) {
    Write-Host "按 -Force 重建虚拟环境：$venvDir"
    Remove-Item -LiteralPath $venvDir -Recurse -Force
}

if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "创建虚拟环境：$venvDir"
    & $basePython -m venv $venvDir
    if ($LASTEXITCODE -ne 0) {
        throw "创建虚拟环境失败（退出码 $LASTEXITCODE）。请确认磁盘可写：$venvDir"
    }
} else {
    Write-Host "复用已有虚拟环境：$venvDir"
}

# 兼容非 Windows 的布局，重新取一次路径。
if (-not (Test-Path -LiteralPath $venvPython)) {
    $venvPython = Join-Path $venvDir 'bin/python'
}
if (-not (Test-Path -LiteralPath $venvPython)) {
    throw "虚拟环境创建后未找到解释器：$venvPython"
}

$sources = New-Object System.Collections.Generic.List[string]
if (-not [string]::IsNullOrWhiteSpace($IndexUrl)) {
    $sources.Add($IndexUrl.Trim())
} else {
    $sources.Add('')  # 空字符串代表默认 PyPI 源
    $sources.Add('https://pypi.tuna.tsinghua.edu.cn/simple')
}

$installed = $false
foreach ($source in $sources) {
    $label = if ([string]::IsNullOrEmpty($source)) { '默认 PyPI 源' } else { $source }
    Write-Host ''
    Write-Host "安装依赖（$label）..."
    $pipArgs = @(
        '-m', 'pip', 'install', '--upgrade',
        '--disable-pip-version-check', '--retries', '1', '--timeout', '20',
        'yt-dlp[default]', 'imageio-ffmpeg'
    )
    if (-not [string]::IsNullOrEmpty($source)) {
        $pipArgs += @('-i', $source)
    }
    & $venvPython @pipArgs
    if ($LASTEXITCODE -eq 0) {
        $installed = $true
        break
    }
    if ($source -eq $sources[$sources.Count - 1]) {
        Write-Warning "从 $label 安装失败（退出码 $LASTEXITCODE）。"
    } else {
        Write-Warning "从 $label 安装失败（退出码 $LASTEXITCODE），尝试下一个源。"
    }
}

if (-not $installed) {
    throw '依赖安装失败。请检查网络或代理后重试，也可用 -IndexUrl 指定可用镜像源。'
}

Write-Host ''
Write-Host '运行环境体检...'
& $venvPython -m ytdl doctor
$doctorExit = $LASTEXITCODE

Write-Host ''
if ($doctorExit -eq 0) {
    Write-Host '环境已就绪。'
} else {
    Write-Warning '体检未全部通过，请按上面的建议补齐依赖后重新运行 doctor。'
}
Write-Host "Python：$venvPython"
if ($isWindowsPlatform) {
    Write-Host "启动器：$(Join-Path $venvDir 'Scripts\pythonw.exe')（双击 ytdl-app.pyw 使用）"
}
Write-Host '下一步：双击仓库根目录的 ytdl-app.pyw，或运行 创建桌面快捷方式.ps1 生成桌面图标。'
exit $doctorExit
