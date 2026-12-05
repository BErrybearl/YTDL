<#
.SYNOPSIS
在当前用户桌面创建或更新「YTDL 视频下载」快捷方式。

.DESCRIPTION
快捷方式指向 pythonw.exe 运行仓库根目录的 ytdl-app.pyw，双击后后台启动 WebUI 并打开浏览器。
默认使用状态目录下 venv 的 pythonw.exe（~/.ytdl/venv/Scripts/pythonw.exe），
venv 不存在时回退到 PATH 中的 pythonw。已存在的同名快捷方式会被覆盖更新。

.PARAMETER Pythonw
手动指定 pythonw.exe 的完整路径，优先于自动探测。

.EXAMPLE
pwsh -NoProfile -File .\创建桌面快捷方式.ps1

.EXAMPLE
pwsh -NoProfile -File .\创建桌面快捷方式.ps1 -Pythonw D:\tools\python\pythonw.exe
#>
[CmdletBinding()]
param(
    [string]$Pythonw = ''
)

$ErrorActionPreference = 'Stop'

$RepoRoot = $PSScriptRoot
$AppScript = Join-Path $RepoRoot 'ytdl-app.pyw'
$LinkName = 'YTDL 视频下载.lnk'

function Get-StateDir {
    <# 状态目录：优先 YTDL_HOME，未设置时为用户主目录下的 .ytdl。 #>
    $override = [Environment]::GetEnvironmentVariable('YTDL_HOME')
    if (-not [string]::IsNullOrWhiteSpace($override)) {
        return [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($override))
    }
    $userProfile = [Environment]::GetFolderPath('UserProfile')
    return (Join-Path $userProfile '.ytdl')
}

function Get-DesktopDir {
    <# 当前用户桌面目录（兼容 OneDrive 重定向）。 #>
    $desktop = [Environment]::GetFolderPath('Desktop')
    if ([string]::IsNullOrWhiteSpace($desktop) -or -not (Test-Path -LiteralPath $desktop)) {
        throw '找不到当前用户桌面目录，请手动创建快捷方式。'
    }
    return $desktop
}

function Resolve-Pythonw {
    <# 按优先级确定无控制台的 Python 解释器。 #>
    param([string]$Requested)

    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        if (-not (Test-Path -LiteralPath $Requested -PathType Leaf)) {
            throw "指定的 pythonw 不存在：$Requested"
        }
        return (Resolve-Path -LiteralPath $Requested).Path
    }

    $isWindowsPlatform = ($env:OS -eq 'Windows_NT')
    if ($isWindowsPlatform) {
        $venvPythonw = Join-Path (Get-StateDir) 'venv\Scripts\pythonw.exe'
        if (Test-Path -LiteralPath $venvPythonw -PathType Leaf) {
            return $venvPythonw
        }
        $found = Get-Command 'pythonw.exe' -ErrorAction SilentlyContinue
        if ($found) {
            return $found.Source
        }
    } else {
        # 类 Unix 环境没有 pythonw，用 venv 解释器占位（不影响 Windows 主场景）。
        $venvPython = Join-Path (Get-StateDir) 'venv/bin/python'
        if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
            return $venvPython
        }
        $found = Get-Command 'python3' -ErrorAction SilentlyContinue
        if ($found) {
            return $found.Source
        }
    }
    throw '未找到 pythonw.exe。请先运行 scripts/setup_env.ps1 创建虚拟环境，或用 -Pythonw 指定路径。'
}

if (-not (Test-Path -LiteralPath $AppScript -PathType Leaf)) {
    throw "找不到启动器：$AppScript（请把本脚本放在仓库根目录运行）。"
}

$target = Resolve-Pythonw -Requested $Pythonw
$desktop = Get-DesktopDir
$linkPath = Join-Path $desktop $LinkName

Write-Host "目标解释器：$target"
Write-Host "启动脚本：  $AppScript"

$shell = New-Object -ComObject WScript.Shell
try {
    $shortcut = $shell.CreateShortcut($linkPath)
    $shortcut.TargetPath = $target
    # 参数里的路径用引号包住，兼容中文与空格。
    $shortcut.Arguments = '"' + $AppScript + '"'
    $shortcut.WorkingDirectory = $RepoRoot
    $shortcut.Description = 'YTDL 本地视频与音频下载（后台启动 WebUI 并打开浏览器）'
    $shortcut.WindowStyle = 7  # 最小化窗口，pythonw 下无可见窗口
    if (Test-Path -LiteralPath $target -PathType Leaf) {
        $shortcut.IconLocation = $target + ',0'
    }
    $shortcut.Save()
} finally {
    [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
}

if (Test-Path -LiteralPath $linkPath -PathType Leaf) {
    Write-Host "已创建/更新快捷方式：$linkPath"
    Write-Host '可从桌面双击启动 YTDL。'
} else {
    throw "快捷方式写入失败：$linkPath"
}
