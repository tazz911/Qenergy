import pandas as pd

from energyiq_ai.config import Config
from energyiq_ai.data import prepare_readings
from energyiq_ai.pattern import detect_patterns
from energyiq_ai.simulate import simulate_readings
from energyiq_ai.spike import detect_spikes


def _near(ts, events, minutes=30):
    return any(abs((e.start - ts).total_seconds()) <= minutes * 60 for e in events)


# ---- M2F1 -------------------------------------------------------------
def test_m2f1_injected_spikes_detected(sim):
    df, truth = sim
    events = detect_spikes(df)
    for ts in truth["spikes"]:
        assert _near(ts, events), f"missed spike at {ts}"


def test_m2f1_few_false_alarms_on_clean_data(clean):
    assert len(detect_spikes(clean)) <= 1


def test_m2f1_severity_and_alert_row(sim):
    df, truth = sim
    ev = next(e for e in detect_spikes(df) if abs((e.start - truth["spikes"][0]).total_seconds()) < 1800)
    assert ev.severity in ("medium", "high") and ev.kind == "spike"
    row = ev.to_alert_row()
    # the database function sets alert_type = 'anomaly' and is_acknowledged = false
    assert set(row) == {"device_id", "severity", "message", "alert_time"}
    # Oman 15:20 -> stored in the database as 11:20 UTC
    assert row["alert_time"] == (ev.start - pd.Timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_m2f1_small_changes_ignored():
    idx = pd.date_range("2026-06-01", periods=12 * 24 * 7, freq="5min")
    df = pd.DataFrame({"timestamp": idx, "power": 300.0})
    df.loc[500:502, "power"] = 900.0     # +600 W, below min jump
    assert detect_spikes(prepare_readings(df)) == []


def test_m2f1_works_on_cold_start_without_history_ceiling():
    idx = pd.date_range("2026-06-01", periods=12 * 24, freq="5min")  # 1 day
    df = pd.DataFrame({"timestamp": idx, "power": 300.0})
    df.loc[200:201, "power"] = 5000.0
    ev = detect_spikes(prepare_readings(df))
    assert len(ev) == 1 and ev[0].peak_w == 5000.0


def test_m2f1_routine_load_is_learned_and_not_reported():
    """A 3 kW heater every day at 06:00 should be flagged on a 3-day-old
    system only until enough history exists to learn it."""
    idx = pd.date_range("2026-06-01", periods=12 * 24 * 10, freq="5min")
    df = pd.DataFrame({"timestamp": idx, "power": 300.0})
    daily = (df["timestamp"].dt.hour == 6) & (df["timestamp"].dt.minute < 20)
    df.loc[daily, "power"] = 3300.0
    assert detect_spikes(prepare_readings(df)) == []


# ---- M2F2 -------------------------------------------------------------
def test_m2f2_injected_patterns_detected(sim):
    df, truth = sim
    res = detect_patterns(df)
    assert res.ran
    (s, e), = truth["pattern"]                      # slow ramp, no sharp edge
    assert any(ev.start < e and ev.end > s for ev in res.events), "missed the ramp"
    (ss, se), = truth["stuck"]                      # stuck heater overnight
    assert any(ev.start < se and ev.end > ss and ev.severity == "high" for ev in res.events)


def test_m2f2_ramp_is_not_a_spike(sim):
    df, truth = sim
    (s, e), = truth["pattern"]
    assert not any(s <= ev.start <= e for ev in detect_spikes(df))


def test_m2f2_quiet_on_clean_data(clean):
    res = detect_patterns(clean)
    assert res.ran and len([e for e in res.events if e.severity != "low"]) <= 2


def test_m2f2_refuses_with_too_little_history():
    df, _ = simulate_readings(days=3, inject_faults=False)
    res = detect_patterns(prepare_readings(df))
    assert not res.ran and "need at least" in res.note and res.events == []


def test_m2f2_deterministic(sim):
    df, _ = sim
    a = [(e.start, e.end) for e in detect_patterns(df).events]
    b = [(e.start, e.end) for e in detect_patterns(df).events]
    assert a == b
