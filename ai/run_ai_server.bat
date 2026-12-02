@echo off
title EnergyIQ AI server (CAT C)
cd /d "%~dp0"
if not exist .venv (
  echo First time: installing numpy, pandas, scikit-learn ... ^(1-2 minutes^)
  python -m venv .venv
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
echo Keep this window OPEN while the EnergyIQ app is running. Close it to stop.
echo.
.venv\Scripts\python -m energyiq_ai.server
pause
