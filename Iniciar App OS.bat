@echo off
cd /d "%~dp0"

powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $response = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/' -UseBasicParsing -TimeoutSec 2; if ($response.StatusCode -eq 200) { Start-Process 'http://127.0.0.1:8765/'; exit 0 } } catch { }; exit 1"
if not errorlevel 1 exit /b 0

start "App OS" /D "%~dp0" py app.py
powershell -NoProfile -ExecutionPolicy Bypass -Command "$url = 'http://127.0.0.1:8765/'; $deadline = (Get-Date).AddSeconds(30); do { try { $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 1; if ($response.StatusCode -eq 200) { Start-Process $url; exit 0 } } catch { }; Start-Sleep -Milliseconds 500 } while ((Get-Date) -lt $deadline); Write-Error 'O app não respondeu em 30 segundos. Confira a janela do servidor.'; exit 1"
if errorlevel 1 pause
