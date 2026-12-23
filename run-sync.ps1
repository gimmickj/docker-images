<#
.SYNOPSIS
    本地一键同步 images.txt 中的上游镜像到华为云 SWR。
.NOTES
    SWR 用户名/密码自动从本机 Windows 凭据管理器读取（先执行 docker login 保存长期登录指令），
    不需要在脚本里明文写密码；也可通过环境变量 SWR_USERNAME / SWR_PASSWORD 覆盖。
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\run-sync.ps1
#>
$ErrorActionPreference = "Stop"
$env:SWR_REGISTRY = "swr.cn-east-3.myhuaweicloud.com"
$env:SWR_ORG = "ymjake"
$env:UPSTREAM_MIRROR = "https://proxy.vvvv.ee"
$env:SYNC_ARCH = "amd64"
Set-Location $PSScriptRoot
python sync.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
