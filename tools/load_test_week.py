"""Load ONE SIMULATED WEEK of readings for one device, so the AI (CAT C) has history.

!! This is SIMULATED data (energyiq_ai/simulate.py: a house with AC, fridge,
!! cooking, standby), NOT measured by a sensor. Say so when you show it.

It is sent the same way the ESP32 sends readings (ingest_device_reading in
003_cat_b.sql), one reading per 5 minutes, with planted problems so every AI
feature has something to find:
    day 3  15:20      sudden spike  +3.5 kW for 10 min       (M2F1)
    day 5  02:00-07:30 heater stuck on at night +2 kW        (M2F2)
    day 6  08:00-12:00 slow rise to +1.5 kW, no sudden jump   (M2F2)

    ai\\.venv\\Scripts\\python tools\\load_test_week.py --device SERIAL:API_KEY --until "2026-12-02T09:15:00Z"

--until = the time of the first LIVE reading (UTC), so simulated and live
readings never overlap. The database only accepts readings up to 7 days old.
Running it twice is safe: the same device + time is saved only once.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai"))
from energyiq_ai.simulate import simulate_readings  # noqa: E402

SUPABASE_URL = "https://pdhcblffmifxagfaduoj.supabase.co"
PUBLISHABLE_KEY = "sb_publishable_sOYLPyexKVTdihRxVGjI9Q_IB2EuENh"
OMAN = pd.Timedelta(hours=4)
STEP_MIN = 5


def make_week(until_utc: pd.Timestamp, scale: float = 0.6, seed: int = 21,
              now_utc: pd.Timestamp | None = None) -> pd.DataFrame:
    """Readings every 5 min from (7 days ago + 15 min) to until (UTC, no time zone label)."""
    now_utc = now_utc if now_utc is not None else pd.Timestamp.now(tz="UTC").tz_convert(None)
    oldest = now_utc - pd.Timedelta(days=7)        # the database refuses readings older than 7 days
    start_utc = (oldest + pd.Timedelta(minutes=30)).ceil("5min")   # 30 min spare: sending takes time
    start_local = (start_utc + OMAN).floor("D")                       # simulate whole local days
    days = int(((until_utc + OMAN) - start_local) / pd.Timedelta(days=1)) + 1
    df, _ = simulate_readings("week", "Kitchen", days=days, seed=seed, scale=scale,
                              inject_faults=False, freq_min=STEP_MIN, start=start_local)
    t = df["timestamp"]
    hour = (t.dt.hour + t.dt.minute / 60).to_numpy()
    day = (t.dt.normalize() - start_local).dt.days.to_numpy()
    power = df["power"].to_numpy(dtype=float, copy=True)
    power[(day == 3) & (hour >= 15 + 20 / 60) & (hour < 15.5)] += 3500.0
    power[(day == 5) & (hour >= 2) & (hour < 7.5)] += 2000.0
    ramp = (day == 6) & (hour >= 8) & (hour < 12)
    power[ramp] += np.clip((hour[ramp] - 8) / 2, 0, 1) * 1500.0
    df["power"] = power.round(1)
    df["current"] = (df["power"] / (df["voltage"] * df["power_factor"])).round(3)
    df["timestamp_utc"] = t - OMAN
    keep = (df["timestamp_utc"] >= start_utc) & (df["timestamp_utc"] < until_utc)
    return df[keep].reset_index(drop=True)


def send(serial: str, key: str, row) -> None:
    body = json.dumps({
        "p_serial": serial, "p_api_key": key,
        "p_timestamp": row.timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "p_voltage": float(row.voltage), "p_current": float(row.current),
        "p_power": float(row.power),
        "p_energy_kwh": round(float(row.power) * STEP_MIN / 60 / 1000, 7),
        "p_power_factor": float(row.power_factor),
    }).encode()
    req = urllib.request.Request(
        f"{SUPABASE_URL}/rest/v1/rpc/ingest_device_reading", data=body, method="POST",
        headers={"apikey": PUBLISHABLE_KEY, "Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20).read()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", required=True, help="SERIAL:API_KEY")
    ap.add_argument("--until", required=True, help="first live reading time, UTC")
    ap.add_argument("--dry-run", action="store_true", help="only make the data, send nothing")
    args = ap.parse_args()
    serial, key = args.device.rsplit(":", 1)
    until = pd.Timestamp(args.until).tz_convert(None) if pd.Timestamp(args.until).tz else pd.Timestamp(args.until)
    week = make_week(until)
    print(f"{len(week)} simulated readings, {week.timestamp_utc.min()} to {week.timestamp_utc.max()} UTC")
    if args.dry_run:
        return 0
    for n, row in enumerate(week.itertuples(), 1):
        for attempt in range(3):
            try:
                send(serial, key, row)
                break
            except urllib.error.HTTPError as e:
                print(f"refused ({e.code}): {e.read().decode()[:200]}")
                return 1
            except urllib.error.URLError:
                if attempt == 2:
                    raise
        if n % 200 == 0 or n == len(week):
            print(f"  {n}/{len(week)} sent", flush=True)
    print("Done. Open the app -> Analytics -> Run AI (Demo data OFF).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
