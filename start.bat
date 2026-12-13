@echo off
cd /d "%~dp0"
if "%AUTOPILOT_PORT%"=="" set AUTOPILOT_PORT=8095
if "%LOOPFORGE_URL%"=="" set LOOPFORGE_URL=http://127.0.0.1:8090
echo Starting LoopForge Autopilot on http://localhost:%AUTOPILOT_PORT% (LoopForge: %LOOPFORGE_URL%) ...
python server.py --host 0.0.0.0 --port %AUTOPILOT_PORT% --loopforge-url %LOOPFORGE_URL%
