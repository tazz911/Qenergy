@echo off
title EnergyIQ AI demo (CAT C)
cd /d "%~dp0"
if not exist .venv (
  echo First time: installing numpy, pandas, scikit-learn ... ^(1-2 minutes^)
  python -m venv .venv
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
echo Running the tests...
.venv\Scripts\python -m pytest -q
echo.
echo Running the AI on a simulated 3-zone house (21 days, problems planted on purpose)...
.venv\Scripts\python -m energyiq_ai.cli --demo
pause
