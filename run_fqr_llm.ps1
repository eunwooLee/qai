$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = "C:\Users\eunwo\anaconda3\envs\pythonProject\python.exe"

if (-not (Test-Path $python)) {
  throw "Python executable not found: $python"
}

Push-Location $root
try {
  & $python -m uvicorn app_server:app --host 127.0.0.1 --port 8001
} finally {
  Pop-Location
}
