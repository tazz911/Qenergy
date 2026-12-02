# EnergyIQ — AI-Based Smart Energy Monitoring and Anomaly Detection System

Flutter app + Supabase (PostgreSQL) database.

## Set up on a new PC
1. Install Flutter and Git.
2. `git clone https://github.com/tazz911/Qenergy.git`
3. `cd` into the project folder, then `flutter pub get`
4. `flutter run`

The app connects to the shared Supabase project (see `lib/core/config/supabase_config.dart`),
so every PC sees the same data.

## Database
- Schema: `supabase/schema.sql` (tables: profiles, zones, devices, energy_readings, alerts).
- `supabase/002_app_features.sql`: settings columns + chart functions (run after schema.sql; safe to re-run).
- To rebuild: Supabase → SQL Editor → paste `schema.sql` → Run (**deletes all data**), then `002_app_features.sql`, then `003_cat_b.sql`, then `004_cat_c.sql`.
- `supabase/003_cat_b.sql`: ESP32 readings with timestamps, edge alerts and limits (run after 002; safe to re-run, keeps all data).
- `supabase/004_cat_c.sql`: AI functions `ai_readings` + `ai_save_alerts` (run after 003; safe to re-run, keeps all data).
- The Python fake meter calls `ingest_reading`. The ESP32 uses the functions in `003_cat_b.sql`.

## ESP32 and MQTT (CAT B)
ESP32 → MQTT broker (TLS) → `bridge/` (Node.js / Express) → Supabase → app.
Full steps: `firmware/HOW_TO_DEMO.txt`. Bridge tests: `cd bridge`, `npm ci --ignore-scripts`, `npm test`.

## AI (CAT C)
App -> `ai/` AI server (Python, Isolation Forest) -> Supabase. Start `ai/run_ai_server.bat`; results are on the Analytics screen.
Details: `ai/README.md`. Tests: `ai/run_ai_demo.bat`.

## Test without hardware
`python tools/meter_simulator.py --device SERIAL:API_KEY` (serial + key are shown when you tap a device in the app).

Never commit the Supabase secret / service_role key, the database password or `bridge/.env`.
