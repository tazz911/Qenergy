@echo off
title EnergyIQ MQTT Bridge
cd /d "%~dp0"
if not exist .env (
  echo First copy .env.example, name the copy .env and fill it in.
  pause
  exit /b 1
)
if not exist node_modules (
  echo First open a terminal in this folder and run:  npm ci --ignore-scripts
  pause
  exit /b 1
)
echo Keep this window OPEN while the ESP32 is sending data. Close it to stop.
echo.
node --env-file=.env server.js
pause
