"""The AI server: app -> server -> (pretend) Supabase -> AI -> answer."""
import json
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer

import pandas as pd
import pytest

from energyiq_ai import server
from energyiq_ai.simulate import simulate_readings

NOW_UTC = pd.Timestamp("2026-06-21 20:00")      # last simulated day, 00:00 Oman time next day


def _db_rows():
    """21 simulated days, sent like the database does: UTC times with a 'Z'."""
    df, _ = simulate_readings()
    df["timestamp"] = (df["timestamp"] - pd.Timedelta(hours=4)).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return df.to_dict("records")


def test_real_mode_reads_as_user_and_saves_only_recent_anomalies():
    seen = {}

    def fetch(url, key, token, days):
        seen["fetch"] = (token, days)
        return _db_rows()

    def save(url, key, token, rows):
        seen["save"] = rows
        return len(rows)

    out = server.analyze("a.b.c", demo=False, fetch=fetch, save=save, now=NOW_UTC)
    assert seen["fetch"] == ("a.b.c", 21)
    assert out["mode"] == "real" and out["readings"] > 6000
    assert out["profiles"] and out["anomalies"] and out["recommendations"]
    # only anomalies of the last 24 h become alerts (not the whole 21 days)
    assert len(seen["save"]) < len(out["anomalies"])
    cutoff = (NOW_UTC - pd.Timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert all(r["alert_time"] >= cutoff for r in seen["save"])
    json.dumps(out)                                       # valid JSON for the app


def test_real_mode_with_no_readings():
    out = server.analyze("a.b.c", demo=False, fetch=lambda *a: [], save=lambda *a: 0)
    assert out["readings"] == 0 and "No readings" in out["notes"][0]


def test_demo_mode_never_touches_the_database():
    def boom(*a):
        raise AssertionError("demo must not call Supabase")
    out = server.analyze(None, demo=True, fetch=boom, save=boom)
    assert out["mode"] == "demo" and out["saved_alerts"] == 0 and out["anomalies"]


@pytest.fixture()
def http_server(monkeypatch):
    monkeypatch.setattr(server, "analyze",
                        lambda token, demo: {"mode": "demo" if demo else "real", "token": token,
                                             "anomalies": [], "recommendations": [], "readings": 0})
    srv = HTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _post(base, body, headers=None):
    req = urllib.request.Request(base + "/analyze", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read()), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), dict(e.headers)


def test_http_needs_a_login_token_for_real_data(http_server):
    assert _post(http_server, {"demo": False})[0] == 401
    assert _post(http_server, {"demo": False}, {"Authorization": "Bearer not-a-token"})[0] == 401
    status, body, _ = _post(http_server, {"demo": False}, {"Authorization": "Bearer a.b.c"})
    assert status == 200 and body["token"] == "a.b.c"
    assert _post(http_server, {"demo": True})[0] == 200


def test_http_cors_only_for_the_local_app(http_server):
    _, _, h = _post(http_server, {"demo": True}, {"Origin": "http://localhost:5050"})
    assert h.get("Access-Control-Allow-Origin") == "http://localhost:5050"
    _, _, h = _post(http_server, {"demo": True}, {"Origin": "https://evil.example"})
    assert "Access-Control-Allow-Origin" not in h


def test_http_health_and_limits(http_server):
    with urllib.request.urlopen(http_server + "/health") as r:
        assert json.loads(r.read()) == {"ok": True}
    assert _post(http_server, {"demo": True, "x": "y" * 2000})[0] == 413
