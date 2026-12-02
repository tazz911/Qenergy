"""Talk to Supabase AS THE LOGGED-IN USER (no secret key anywhere).

The app sends us its login token. We pass that same token to Supabase, so
Row Level Security only lets us see and change THAT user's devices.
Both calls are SQL functions from supabase/004_cat_c.sql:

    ai_readings(p_days)      -> the user's readings, averaged per 5 minutes
    ai_save_alerts(p_alerts) -> saves new 'anomaly' alerts (skips copies)
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Callable, Iterable

Transport = Callable[[urllib.request.Request], bytes]


class SupabaseError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _default_transport(req: urllib.request.Request) -> bytes:
    with urllib.request.urlopen(req, timeout=30) as resp:   # noqa: S310 (fixed https URL)
        return resp.read()


def _rpc(url: str, key: str, token: str, name: str, params: dict,
         transport: Transport) -> object:
    req = urllib.request.Request(
        f"{url.rstrip('/')}/rest/v1/rpc/{name}",
        data=json.dumps(params).encode(),
        method="POST",
        headers={"apikey": key, "Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"})
    try:
        return json.loads(transport(req) or b"null")
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            msg = json.loads(exc.read()).get("message", "")
        except Exception:   # noqa: BLE001
            msg = ""
        if status == 404:
            msg = "run supabase/004_cat_c.sql in Supabase first"
        elif status == 401:
            msg = "login expired - log in to the app again"
        raise SupabaseError(status, msg or f"Supabase error {status}") from None
    except urllib.error.URLError as exc:
        raise SupabaseError(503, f"cannot reach Supabase ({exc.reason})") from None


def fetch_readings(url: str, key: str, token: str, days: int = 21,
                   transport: Transport = _default_transport) -> list[dict]:
    """The user's readings of the last `days` days as rows (UTC times)."""
    devices = _rpc(url, key, token, "ai_readings", {"p_days": days}, transport) or []
    rows: list[dict] = []
    for d in devices:
        name = d.get("zone_name") or d.get("device_name")
        for t, p, v, i, pf in zip(d["t"], d["p"], d["v"], d["i"], d["pf"]):
            rows.append({"device_id": d["device_id"], "zone_name": name, "timestamp": t,
                         "power": p, "voltage": v, "current": i, "power_factor": pf})
    return rows


def save_alerts(url: str, key: str, token: str, alert_rows: Iterable[dict],
                transport: Transport = _default_transport) -> int:
    """Save anomaly alerts; returns how many were NEW."""
    rows = list(alert_rows)[:50]
    if not rows:
        return 0
    return int(_rpc(url, key, token, "ai_save_alerts", {"p_alerts": rows}, transport) or 0)
