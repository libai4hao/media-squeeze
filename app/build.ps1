# 轻压 MediaSqueeze 打包脚本（PowerShell 5.1 / 7 通用）
# 用法：.\build.ps1 [-Python <解释器路径>]
# 打包参数只维护 MediaSqueeze.spec 一份，这里不重复描述；产物复制到仓库根目录。
param(
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

if (-not (Test-Path '.venv\Scripts\python.exe')) {
    & $Python -m venv .venv
}
& '.venv\Scripts\python.exe' -m pip install -q --disable-pip-version-check pyinstaller tkinterdnd2

& '.venv\Scripts\python.exe' -m PyInstaller --noconfirm --clean MediaSqueeze.spec

Copy-Item -LiteralPath 'dist\MediaSqueeze.exe' -Destination '..\MediaSqueeze.exe' -Force
if (-not (Test-Path '..\tools\ffmpeg.exe')) {
    Write-Host '提示：..\tools\ffmpeg.exe 不存在，换机器后需自行放 ffmpeg（或设置 FFMPEG_PATH）'
}
Write-Host ('打包完成: ' + (Resolve-Path '..\MediaSqueeze.exe'))