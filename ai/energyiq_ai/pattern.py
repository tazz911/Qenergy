"""M2F2 - Abnormal usage pattern detection (Isolation Forest).

Spike detection catches *sudden* jumps. This catches usage that is
abnormal for the time it happens without any sharp edge: a heater left on
overnight, an AC running flat out at 04:00, a slow ramp, or a whole
afternoon that is far quieter than every other weekday.

Per device, readings are aggregated to hourly features and an
Isolation Forest (scikit-learn, as listed in the report's software
requirements) scores how unusual each hour is. To keep false alarms low
an hour is reported only if the forest calls it an outlier AND it also
differs from the device's own typical value for that (weekday/weekend,
hour-of-day) slot by a meaningful, robustly-scaled amount.

It needs history. Below `pattern_min_history_days` it declines to run and
says so (the report's own "AI needs enough historical data" limitation).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from .config import Config, DEFAULT_CONFIG
from .data import to_grid
from .events import AnomalyEvent


@dataclass
class PatternResult:
    events: list[AnomalyEvent]
    ran: bool
    note: str = ""


def hourly_features(grid: pd.DataFrame, cfg: Config = DEFAULT_CONFIG) -> pd.DataFrame:
    p = grid["power"]
    g = p.resample("1h")
    feats = pd.DataFrame({
        "mean_w": g.mean(),
        "max_w": g.max(),
        "std_w": g.std().fillna(0.0),
        "n": g.count(),
    })
    per_hour = int(round(pd.Timedelta("1h") / pd.Timedelta(cfg.resample_freq)))
    feats = feats[feats["n"] >= max(per_hour // 2, 1)].drop(columns="n")
    h = feats.index.hour
    feats["hour"] = h
    feats["weekend"] = np.isin(feats.index.day_of_week, cfg.weekend_days).astype(int)
    feats["hour_sin"] = np.sin(2 * np.pi * h / 24)
    feats["hour_cos"] = np.cos(2 * np.pi * h / 24)
    return feats


def _expected_profile(feats: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Median and robust scale of mean_w per (weekend, hour) slot, with
    fallback to hour-only when a slot has too few samples."""
    keys = list(zip(feats["weekend"], feats["hour"]))
    by_slot = feats.groupby(["weekend", "hour"])["mean_w"]
    med_slot = by_slot.median()
    cnt_slot = by_slot.count()
    mad_slot = by_slot.apply(lambda s: np.median(np.abs(s - np.median(s))))
    by_hour = feats.groupby("hour")["mean_w"]
    med_hour = by_hour.median()
    mad_hour = by_hour.apply(lambda s: np.median(np.abs(s - np.median(s))))

    exp, scale = [], []
    for wk, hr in keys:
        if cnt_slot.get((wk, hr), 0) >= 4:
            exp.append(med_slot[(wk, hr)])
            scale.append(1.4826 * mad_slot[(wk, hr)])
        else:
            exp.append(med_hour[hr])
            scale.append(1.4826 * mad_hour[hr])
    return (pd.Series(exp, index=feats.index), pd.Series(scale, index=feats.index))


def detect_patterns(
    device_df: pd.DataFrame,
    cfg: Config = DEFAULT_CONFIG,
    grid: pd.DataFrame | None = None,
) -> PatternResult:
    if grid is None:
        grid = to_grid(device_df, cfg)
    device_id = str(device_df["device_id"].iloc[0])
    zone = grid["zone_name"].iloc[-1] if "zone_name" in grid else None

    feats = hourly_features(grid, cfg)
    days = feats.index.normalize().nunique()
    if days < cfg.pattern_min_history_days or len(feats) < 24 * cfg.pattern_min_history_days // 2:
        return PatternResult([], False,
                             f"Only {days} day(s) of data; need at least "
                             f"{cfg.pattern_min_history_days} to learn normal patterns.")

    expected, scale = _expected_profile(feats)
    feats = feats.assign(expected_w=expected, dev_w=feats["mean_w"] - expected)

    X = feats[["mean_w", "max_w", "std_w", "dev_w",
               "hour_sin", "hour_cos", "weekend"]].to_numpy()
    forest = IsolationForest(
        n_estimators=cfg.pattern_n_estimators,
        contamination=cfg.pattern_contamination,
        random_state=cfg.random_state,
    ).fit(X)
    feats["outlier"] = forest.predict(X) == -1
    feats["score"] = forest.score_samples(X)

    need = np.maximum(cfg.pattern_min_deviation_w, cfg.pattern_dev_mads * scale.to_numpy())
    flagged = feats["outlier"].to_numpy() & (feats["dev_w"].abs().to_numpy() > need)
    feats["flagged"] = flagged
    if not flagged.any():
        return PatternResult([], True, "No abnormal usage patterns found.")

    # merge consecutive flagged hours with the same direction
    idx = feats.index
    events: list[AnomalyEvent] = []
    run: list[pd.Timestamp] = []
    run_dir = None

    def close(run: list[pd.Timestamp], direction: str) -> None:  # noqa: C901
        seg = feats.loc[run]
        mean_w = float(seg["mean_w"].mean())
        exp_w = float(seg["expected_w"].mean())
        rel = abs(mean_w - exp_w) / max(exp_w, 100.0)
        ab = abs(mean_w - exp_w)
        sev = ("high" if rel >= 2.0 and ab >= cfg.pattern_high_abs_w
               else "medium" if rel >= 1.0 and ab >= cfg.pattern_medium_abs_w else "low")
        if direction == "low":
            sev = "low"
        t0, t1 = run[0], run[-1] + pd.Timedelta("1h")
        span_h = int((t1 - t0) / pd.Timedelta("1h"))
        word = "higher" if direction == "high" else "lower"
        msg = (f"AI: unusual usage on {t0:%a %d %b} {t0:%H:%M}-{t1:%H:%M}: averaged {mean_w:,.0f} W, "
               f"{rel * 100:.0f}% {word} than the usual {exp_w:,.0f} W for this time.")
        events.append(AnomalyEvent(
            kind="pattern", device_id=device_id, zone_name=zone,
            start=t0, end=t1, severity=sev,
            peak_w=float(seg["max_w"].max()), baseline_w=exp_w, message=msg,
            direction=direction,
            details={"mean_w": round(mean_w, 1), "expected_w": round(exp_w, 1),
                     "hours": span_h,
                     "min_score": round(float(seg["score"].min()), 3)},
        ))

    for ts in idx[flagged]:
        d = "high" if feats.at[ts, "dev_w"] > 0 else "low"
        # one quiet hour inside an episode does not end it
        if run and ts - run[-1] <= pd.Timedelta("2h") and d == run_dir:
            run.append(ts)
        else:
            if run:
                close(run, run_dir)
            run, run_dir = [ts], d
    if run:
        close(run, run_dir)

    return PatternResult(events, True, f"{len(events)} abnormal pattern(s) found.")
