import json

import pandas as pd
import pytest

from energyiq_ai.analysis import analyze_consumption
from energyiq_ai.config import Config
from energyiq_ai.data import prepare_readings
from energyiq_ai.pipeline import run_pipeline
from energyiq_ai.simulate import simulate_readings


# ---- M1F1 Analyze user consumption patterns ----------------------------
def test_m1f1_profile_basics(clean):
    p = analyze_consumption(clean)
    assert p.days == 21 and p.coverage == 1.0 and p.complete_days
    assert 8 < p.avg_daily_kwh < 30
    assert len(p.hourly_profile_w) == 24
    assert 12 <= p.peak_hour <= 17                  # simulated AC afternoon
    assert 40 < p.baseload_w < 140                  # simulated standby is 70 W
    assert p.weekend_avg_kwh > p.weekday_avg_kwh * 0.95


def test_m1f1_energy_matches_integral():
    idx = pd.date_range("2026-06-01", periods=12 * 24 * 2, freq="5min")
    df = pd.DataFrame({"timestamp": idx, "power": 1000.0})      # 1 kW flat = 24 kWh/day
    p = analyze_consumption(prepare_readings(df))
    assert p.avg_daily_kwh == pytest.approx(24.0, rel=0.01)


def test_m1f1_offline_days_excluded():
    idx = pd.date_range("2026-06-01", periods=12 * 24 * 4, freq="5min")
    df = pd.DataFrame({"timestamp": idx, "power": 500.0})
    df = df[~((df["timestamp"] >= "2026-06-03") & (df["timestamp"] < "2026-06-04"))]
    p = analyze_consumption(prepare_readings(df))
    assert p.days == 3 and p.coverage < 1.0


def test_m1f1_short_test_session_still_analysed():
    """A real meter that only ran for 1 hour (like a Wokwi test)."""
    idx = pd.date_range("2026-12-02 10:00", periods=12, freq="5min")
    df = pd.DataFrame({"timestamp": idx, "power": 2000.0})
    p = analyze_consumption(prepare_readings(df))
    assert not p.complete_days and p.days == 1
    assert p.total_kwh == pytest.approx(2.0, rel=0.01)    # 12 steps of 5 min = 1 h at 2 kW
    assert p.baseload_share == pytest.approx(1.0)          # flat 2 kW = all of it always on


def test_m1f2_standby_tip_also_on_a_partial_day():
    """A meter that has run only 6 hours still gets the standby tip."""
    idx = pd.date_range("2026-12-02 13:00", periods=12 * 6, freq="5min")
    df = pd.DataFrame({"timestamp": idx, "power": 600.0})
    df.loc[30:40, "power"] = 2500.0                      # some real use on top
    r = run_pipeline(df)
    assert any(t.title.startswith("High standby use") for t in r.recommendations)


# ---- M1F2 Generate energy-saving recommendations ------------------------
def test_m1f2_saving_tips_from_the_analysis(clean):
    r = run_pipeline(clean)
    saving = [t for t in r.recommendations if t.category == "saving"]
    assert saving and all(t.message and "nan" not in t.message.lower() for t in saving)
    assert any(t.title.startswith("Busiest time is around") for t in saving)


def test_m1f2_standby_tip_when_always_on_is_high():
    idx = pd.date_range("2026-06-01", periods=12 * 24 * 3, freq="5min")
    df = pd.DataFrame({"timestamp": idx, "power": 400.0})        # all of it is always-on
    r = run_pipeline(df)
    tip = next(t for t in r.recommendations if t.title.startswith("High standby use"))
    assert tip.est_saving_kwh_month == pytest.approx(400 * 0.25 * 24 * 30 / 1000, rel=0.05)


# ---- M1F3 Personalized tips based on anomalies -------------------------
def test_m1f3_anomaly_tips_follow_the_found_anomalies(sim):
    df, _ = sim
    r = run_pipeline(df)
    anomaly_tips = [t for t in r.recommendations if t.category == "anomaly"]
    assert anomaly_tips
    assert any(t.title.startswith("Sudden spike on") for t in anomaly_tips)
    assert any(t.title.startswith("Unusual usage on") for t in anomaly_tips)


def test_m1f3_recurring_spike_tip():
    idx = pd.date_range("2026-06-01", periods=12 * 24 * 10, freq="5min")
    df = pd.DataFrame({"timestamp": idx, "power": 300.0})
    for d in (3, 5, 7, 9):            # 5 kW burst at 14:00 on 4 of 10 days
        s = (d * 24 + 14) * 12
        df.loc[s:s + 1, "power"] = 5300.0
    r = run_pipeline(df)
    assert any(t.title.startswith("Spike again and again around 14:00") for t in r.recommendations)


def test_m1f3_tiny_anomalies_do_not_produce_tips(building):
    r = run_pipeline(building)
    for t in r.recommendations:
        if t.title.startswith("Unusual usage"):
            assert t.evidence["excess_kwh"] >= Config().min_tip_excess_kwh


# ---- only the Word file's features -------------------------------------
def test_only_word_file_categories(sim):
    df, _ = sim
    r = run_pipeline(df)
    assert {t.category for t in r.recommendations} <= {"saving", "anomaly"}
    assert set(r.to_dict()) == {"profiles", "anomalies", "recommendations", "notes"}


def test_recommendations_sorted_and_capped(sim):
    df, _ = sim
    r = run_pipeline(df)
    order = {"high": 0, "medium": 1, "low": 2}
    pr = [order[t.priority] for t in r.recommendations]
    assert pr == sorted(pr) and len(r.recommendations) <= Config().max_recommendations


# ---- pipeline ---------------------------------------------------------
def test_pipeline_alert_rows_for_the_database(sim):
    df, _ = sim
    r = run_pipeline(df)
    rows = r.alert_rows()
    assert rows and all(set(x) == {"device_id", "severity", "message", "alert_time"} for x in rows)
    assert all(x["alert_time"].endswith("Z") for x in rows)
    later = r.alert_rows(since=pd.Timestamp("2026-06-15"))
    assert 0 < len(later) < len(rows)


def test_pipeline_short_history_note_and_no_crash():
    df, _ = simulate_readings(days=3, inject_faults=False)
    r = run_pipeline(df)
    assert any("need at least" in n for n in r.notes)
    assert r.profiles and r.recommendations


def test_pipeline_report_is_json(sim):
    df, _ = sim
    json.dumps(run_pipeline(df).to_dict(), default=str)


def test_pipeline_multi_zone(building):
    r = run_pipeline(building)
    assert len(r.profiles) == 3
    assert {s.device_id for s in r.spikes} <= {"esp32-001"}   # problems only planted in zone 1
