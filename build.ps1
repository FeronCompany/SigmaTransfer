$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot
python build.py
if ($LASTEXITCODE -ne 0) {
    Write-Host "打包失败，请查看上方输出。" -ForegroundColor Red
    exit $LASTEXITCODE
}
