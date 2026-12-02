import json
import urllib.error

import pandas as pd
import pytest

from energyiq_ai.data import coverage, prepare_readings, to_grid, to_utc_iso
from energyiq_ai.supabase_io import SupabaseError, fetch_readings, save_alerts


def test_report_style_column_names_are_normalised():
    raw = pd.DataFrame({"device_ ID": ["a", "a"], "Timestamp": ["2026-06-01 00:00", "2026-06-01 00:05"],
                        "Power": [100, 120], "power_factor": [0.9, 0.9]})
    df = prepare_readings(raw)
    assert {"device_id", "timestamp", "power"} <= set(df.columns)


def test_power_derived_from_v_i_pf():
    raw = pd.DataFrame({"timestamp": ["2026-06-01 00:00"], "voltage": [240], "current": [5], "power_factor": [0.9]})
    assert prepare_readings(raw)["power"].iloc[0] == pytest.approx(1080)


def test_bad_rows_dropped_and_duplicates_removed():
    raw = pd.DataFrame({"timestamp": ["2026-06-01 00:00", "2026-06-01 00:00", "bad", "2026-06-01 00:05"],
                        "power": [100, 110, 50, -5]})
    df = prepare_readings(raw)
    assert len(df) == 1 and df["power"].iloc[0] == 110


def test_empty_input_raises():
    with pytest.raises(ValueError):
        prepare_readings([])


def test_gaps_stay_nan_not_filled():
    raw = pd.DataFrame({"timestamp": ["2026-06-01 00:00", "2026-06-01 01:00"], "power": [100, 100]})
    grid = to_grid(prepare_readings(raw))
    assert grid["power"].isna().sum() > 0 and coverage(grid) < 0.5


def test_database_utc_times_become_oman_time_and_back():
    rows = [{"device_id": "d", "timestamp": "2026-12-02T10:00:00+00:00", "power": 100}]
    df = prepare_readings(rows)                       # time zone found -> UTC + 4
    assert df["timestamp"].iloc[0] == pd.Timestamp("2026-12-02 14:00")
    assert to_utc_iso(df["timestamp"].iloc[0]) == "2026-12-02T10:00:00Z"
    df2 = prepare_readings([{"timestamp": "2026-12-02 14:00", "power": 1}])   # no zone = local
    assert df2["timestamp"].iloc[0] == pd.Timestamp("2026-12-02 14:00")


def test_supabase_calls_use_the_user_token_and_rpc_functions():
    calls = []

    def fake(req):
        calls.append(req)
        if req.full_url.endswith("ai_readings"):
            return json.dumps([{"device_id": "dev-1", "device_name": "Meter", "zone_name": "Kitchen",
                                "t": ["2026-12-02T10:00:00+00:00", "2026-12-02T10:05:00+00:00"],
                                "p": [100.0, 120.0], "v": [230.0, 231.0], "i": [0.5, 0.6],
                                "pf": [0.9, None]}]).encode()
        return b"2"

    rows = fetch_readings("https://x.supabase.co", "pub", "user.jwt.token", days=21, transport=fake)
    assert len(rows) == 2 and rows[0]["zone_name"] == "Kitchen" and rows[1]["power"] == 120.0
    assert calls[0].headers["Authorization"] == "Bearer user.jwt.token"
    assert calls[0].headers["Apikey"] == "pub"
    assert json.loads(calls[0].data) == {"p_days": 21}
    assert save_alerts("https://x.supabase.co", "pub", "t", [{"a": 1}], transport=fake) == 2
    assert save_alerts("https://x.supabase.co", "pub", "t", [], transport=fake) == 0
    assert len(calls) == 2


def test_supabase_missing_function_gives_clear_message():
    def fake(req):
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
    with pytest.raises(SupabaseError, match="004_cat_c.sql"):
        fetch_readings("https://x.supabase.co", "pub", "t", transport=fake)
