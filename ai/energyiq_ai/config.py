"""Settings for the EnergyIQ AI (CAT C).

Every number that is a choice (thresholds, history needed, time zone) is
here, so it can be changed without touching the AI code.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    # ---- data -----------------------------------------------------------
    # Readings are averaged into 5-minute steps before the AI looks at them.
    resample_freq: str = "5min"
    # A gap longer than this many steps = meter offline: not counted as energy.
    max_gap_steps: int = 3
    # Oman time = UTC + 4 hours (no summer time). The database stores UTC.
    utc_offset_hours: int = 4
    # Oman weekend = Friday + Saturday (Monday = 0 ... Sunday = 6).
    weekend_days: tuple = (4, 5)

    # ---- M1F1 analysis ----------------------------------------------------
    # A day counts as "complete" if at least this share of its readings exist.
    min_day_coverage: float = 0.8

    # ---- M2F1 sudden spike detection --------------------------------------
    spike_window_steps: int = 24     # compare with the last 2 hours (24 x 5 min)
    spike_z_threshold: float = 4.0   # how unusual (robust z-score)
    spike_min_jump_w: float = 2000.0 # ignore jumps smaller than 2 kW (kettle, iron)
    spike_hour_margin: float = 2.0   # must be 2x the normal daily peak for that hour
    spike_min_history_days: int = 5  # days needed to learn the normal peak per hour
    spike_min_scale_w: float = 50.0  # so a perfectly flat load is not "infinitely" unusual
    spike_merge_gap_steps: int = 2   # flagged samples this close = one spike
    spike_high_ratio: float = 5.0    # peak / normal level for "high"
    spike_medium_ratio: float = 3.0  # peak / normal level for "medium"

    # ---- M2F2 abnormal usage pattern detection (Isolation Forest) ---------
    pattern_min_history_days: int = 7
    pattern_contamination: float = 0.02      # about 2 % of hours may be outliers
    pattern_n_estimators: int = 200          # number of trees in the forest
    pattern_min_deviation_w: float = 150.0   # hour must differ from normal by this much
    pattern_dev_mads: float = 3.0            # ... and by this many robust sigmas
    pattern_medium_abs_w: float = 300.0
    pattern_high_abs_w: float = 500.0
    random_state: int = 42                   # same input -> same result

    # ---- M1F2 / M1F3 recommendations --------------------------------------
    standby_high_share: float = 0.35         # always-on > 35 % of the day's energy
    standby_reduction_fraction: float = 0.25 # saving estimate for the standby tip
    rising_trend_pct: float = 10.0           # +10 % per day, last week vs first week
    weekend_ratio: float = 1.25              # weekend days use 25 % more
    min_tip_excess_kwh: float = 0.5          # no tip for a smaller unusual excess
    recurring_spike_min_days: int = 3
    max_recommendations: int = 10

    # ---- alerts written to the database -----------------------------------
    # Only anomalies that STARTED in the last 24 h become new alerts, so the
    # first run does not flood the app with old events.
    alert_lookback_hours: int = 24


DEFAULT_CONFIG = Config()
