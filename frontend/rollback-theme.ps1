# Restore the previous (cool blue) theme.
# Run from project root: powershell -File frontend\rollback-theme.ps1
$src = Join-Path $PSScriptRoot "src"
Copy-Item (Join-Path $src "styles.css.backup") (Join-Path $src "styles.css") -Force
Copy-Item (Join-Path $src "App.jsx.backup") (Join-Path $src "App.jsx") -Force
Write-Host "Theme reverted. Vite HMR will reload."
