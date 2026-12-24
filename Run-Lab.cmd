@echo off
setlocal
pushd "%~dp0"
rem The token is entered only in a local masked prompt and is not persisted.
powershell.exe -NoLogo -NoProfile -Command "& { $ErrorActionPreference = 'Stop'; $py = if (Test-Path '.venv\Scripts\python.exe') { (Resolve-Path '.venv\Scripts\python.exe').Path } else { Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.14-64\python.exe' }; if (-not (Test-Path $py)) { $py = (Get-Command python.exe -ErrorAction Stop).Source }; if ($env:QRADAR_LAB_CHECK_ONLY -eq '1') { & $py -c 'from qradar_health.config import load_config; c=load_config(''config/lab.toml'',check_local=False); c.ssl_context(); print(''Local config and CA OK'')'; exit $LASTEXITCODE }; try { if ([string]::IsNullOrWhiteSpace($env:QRADAR_SEC_TOKEN)) { $secret = Read-Host 'QRadar SEC token' -AsSecureString; $env:QRADAR_SEC_TOKEN = [System.Net.NetworkCredential]::new('', $secret).Password; $secret.Dispose() }; & $py -m qradar_health run --config config/lab.toml --live; $rc = $LASTEXITCODE } finally { Remove-Item Env:QRADAR_SEC_TOKEN -ErrorAction SilentlyContinue }; exit $rc }"
set "rc=%ERRORLEVEL%"
popd
echo.
echo Exit code: %rc%
if not "%QRADAR_LAB_CHECK_ONLY%"=="1" pause
exit /b %rc%
