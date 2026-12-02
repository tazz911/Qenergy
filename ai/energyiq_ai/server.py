"""EnergyIQ AI server - the link between the app, the AI and Supabase.

    python -m energyiq_ai.server        (or double-click run_ai_server.bat)

The app (Analytics screen, and every 5 minutes in the background) calls

    POST http://127.0.0.1:8000/analyze      header: Authorization: Bearer <login token>
         body {"demo": false}

and the server then:
 1. reads that user's readings from Supabase (ai_readings, last 21 days)
 2. runs the AI (M1F1, M2F1, M2F2, then M1F2 + M1F3)
 3. saves NEW anomalies of the last 24 h in the alerts table (ai_save_alerts)
    -> the app shows them in Alerts with a pop-up, like the ESP32 alerts
 4. sends the analysis + recommendations back to the app

{"demo": true} runs the same AI on 21 days of simulated data instead and
saves nothing (for showing the AI before there are 7+ days of real data).

It only listens on this PC (127.0.0.1) and only works with a real login
token: it can never see more than the logged-in user could see in the app.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pandas as pd

from .config import DEFAULT_CONFIG
from .pipeline import run_pipeline
from .simulate import simulate_building
from .supabase_io import SupabaseError, fetch_readings, save_alerts

# Same project and PUBLISHABLE key as the app (lib/core/config/supabase_config.dart).
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://pdhcblffmifxagfaduoj.supabase.co")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "sb_publishable_sOYLPyexKVTdihRxVGjI9Q_IB2EuENh")
HISTORY_DAYS = 21

_ALLOWED_ORIGIN = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d{1,5})?$")
_TOKEN = re.compile(r"^[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+$")
_lock = threading.Lock()


def _json_safe(x):
    """NaN / infinity are not valid JSON: turn them into null."""
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: _json_safe(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_json_safe(v) for v in x]
    return x


def analyze(token: str | None, demo: bool, url: str = SUPABASE_URL, key: str = SUPABASE_KEY,
            fetch=fetch_readings, save=save_alerts, now: pd.Timestamp | None = None) -> dict:
    """Run the AI for one user (or on demo data). Returns the JSON for the app."""
    cfg = DEFAULT_CONFIG
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if demo:
        report = run_pipeline(simulate_building(), cfg, utc_input=False)
        out = report.to_dict()
        out.update(mode="demo", saved_alerts=0, analysed_at=stamp,
                   readings=0, history_days=HISTORY_DAYS)
        out["notes"].insert(0, "DEMO: 21 days of simulated data for 3 zones with planted "
                               "problems. Nothing is saved.")
        return _json_safe(out)

    rows = fetch(url, key, token, HISTORY_DAYS)
    if not rows:
        return {"mode": "real", "saved_alerts": 0, "analysed_at": stamp, "readings": 0,
                "history_days": HISTORY_DAYS, "profiles": [], "anomalies": [],
                "recommendations": [],
                "notes": [f"No readings in the last {HISTORY_DAYS} days. Start the meter first."]}
    report = run_pipeline(rows, cfg, utc_input=True)
    now_local = (now if now is not None else pd.Timestamp.now(tz="UTC").tz_convert(None)) \
        + pd.Timedelta(hours=cfg.utc_offset_hours)
    since = now_local - pd.Timedelta(hours=cfg.alert_lookback_hours)
    saved = save(url, key, token, report.alert_rows(since=since))
    out = report.to_dict()
    out.update(mode="real", saved_alerts=saved, analysed_at=stamp, readings=len(rows),
               history_days=HISTORY_DAYS)
    return _json_safe(out)


class Handler(BaseHTTPRequestHandler):
    server_version = "EnergyIQ-AI/1.0"

    def _cors(self) -> None:
        origin = self.headers.get("Origin", "")
        if _ALLOWED_ORIGIN.match(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body, default=str).encode()
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args) -> None:   # no tokens in the log
        pass

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/analyze":
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1024:
            self.rfile.read(min(length, 65536))   # read it first, or Windows drops the answer
            self.close_connection = True
            return self._send(413, {"error": "request too big"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            demo = bool(body.get("demo", False)) if isinstance(body, dict) else False
        except ValueError:
            return self._send(400, {"error": "bad JSON"})
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.startswith("Bearer ") else ""
        if not demo and (len(token) > 4096 or not _TOKEN.match(token)):
            return self._send(401, {"error": "log in to the app first"})
        if not _lock.acquire(timeout=60):
            return self._send(503, {"error": "AI is busy, try again"})
        try:
            result = analyze(token, demo)
            n = result.get("saved_alerts", 0)
            print(f"{datetime.now():%H:%M:%S}  analysis ({result['mode']}): "
                  f"{result.get('readings', 0)} readings, {len(result['anomalies'])} anomalies, "
                  f"{len(result['recommendations'])} tips, {n} new alert(s) saved", flush=True)
            self._send(200, result)
        except SupabaseError as exc:
            print(f"{datetime.now():%H:%M:%S}  Supabase: {exc}", flush=True)
            self._send(502 if exc.status >= 500 else exc.status, {"error": str(exc)})
        except Exception as exc:   # noqa: BLE001
            print(f"{datetime.now():%H:%M:%S}  AI error: {type(exc).__name__}: {exc}", flush=True)
            self._send(500, {"error": "the AI could not analyse the data"})
        finally:
            _lock.release()


def main() -> int:
    port = int(os.environ.get("AI_PORT", "8000"))
    server = HTTPServer(("127.0.0.1", port), Handler)
    print(f"EnergyIQ AI server running: http://127.0.0.1:{port}/health")
    print("Keep this window OPEN while the app is running. Close it to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
