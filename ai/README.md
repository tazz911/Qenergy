# EnergyIQ AI (CAT C)

Python AI for the 5 CAT C features of the report - nothing more:

| ID | Feature (report) | File | How |
|----|------------------|------|-----|
| **Module 1 - AI Recommendation System** | | | |
| M1F1 | Analyze user consumption patterns | `analysis.py` | kWh/day, weekday vs weekend, average power per hour, busiest hour, always-on level, trend |
| M1F2 | Generate energy-saving recommendations | `recommender.py` (`saving_tips`) | rules on the M1F1 analysis |
| M1F3 | Personalized tips based on anomalies | `recommender.py` (`anomaly_tips`) | one tip for each important anomaly, repeated spikes |
| **Module 2 - Anomaly Detection System** | | | |
| M2F1 | Sudden spike detection model | `spike.py` | robust z-score against the last 2 hours + learned normal peak per hour |
| M2F2 | Abnormal usage pattern detection | `pattern.py` | **Isolation Forest** (scikit-learn, as in the report) on hourly features |

## How it is connected

```
ESP32 -> MQTT -> bridge -> Supabase (energy_readings)
                                 |  ai_readings()  (004_cat_c.sql, user's own data only)
                                 v
App --login token--> AI server (this folder, 127.0.0.1:8000) -> AI
                                 |  ai_save_alerts() -> alerts table -> app pop-up + Alerts
                                 v
App Analytics screen <- analysis + anomalies + recommendations
```

* The app calls the AI server when Analytics opens, on **Run AI**, and every 5 minutes.
* The server uses the **user's own login token** - no secret / service_role key anywhere.
* Times: the database is UTC, the AI works in Oman time (UTC+4), alerts are saved in UTC.
* Only anomalies that started in the last 24 h become alerts; the same anomaly is saved once.

## Run

```
run_ai_server.bat          the server the app talks to (keep it open)
run_ai_demo.bat            tests + the AI on a simulated house, in this window
```

Supabase must have `supabase/004_cat_c.sql` (run once, keeps all data, no new tables).

Tests: `.venv\Scripts\python -m pytest -q` (40 tests).

## Limits (honest)

* M2F2 needs at least **7 days** of readings, M2F1 learns the normal peak per hour after
  **5 days** (before that it only uses the 2-hour comparison).
* All thresholds were tuned on **simulated** data (`simulate.py`); check them on real data.
* One meter per zone cannot name the appliance: tips say "check the heater / AC ...".
* kWh savings are estimates.
