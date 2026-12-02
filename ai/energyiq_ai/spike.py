"""M2F1 - Sudden spike detection.

Method (deliberately simple, explainable and cheap enough to run on every
new batch of readings):

1. Compare each sample with the median of the *previous* two hours
   (the current sample is excluded so a spike cannot hide itself).
2. Score it with a robust z-score: (power - median) / (1.4826 * MAD),
   with a floor on the scale so a perfectly flat load does not make a
   30 W wobble look infinite.
3. Flag only if ALL hold:
     - z-score above threshold,
     - absolute jump above `spike_min_jump_w` (ignores kettles/irons),
     - the level reaches `spike_hour_margin` x the device's own typical
       daily peak for that hour of day (learned from history). Ordinary
       combinations (AC starting while a kettle boils) and routines (a
       heater every morning at 06:00) therefore stop being reported once
       the system has a few days of history. Before that (cold start)
       only the first two conditions apply, so expect more false alarms.
4. Merge neighbouring flagged samples into one event and grade severity
   by peak / baseline ratio (escalated one level if above the learned
   ceiling by a wide margin).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import Config, DEFAULT_CONFIG
from .data import to_grid
from .events import AnomalyEvent, bump


def _rolling_median_mad(x: pd.Series, window: int) -> tuple[pd.Series, pd.Series]:
    minp = max(window // 2, 3)
    med = x.rolling(window, min_periods=minp).median()

    def mad(a: np.ndarray) -> float:
        a = a[~np.isnan(a)]
        return float(np.median(np.abs(a - np.median(a)))) if a.size else np.nan

    m = x.rolling(window, min_periods=minp).apply(mad, raw=True)
    return med, m


def hourly_ceiling(power: pd.Series, cfg: Config = DEFAULT_CONFIG) -> pd.Series | None:
    """Typical daily peak for each hour of day (median over days of the
    per-day maximum in that hour). None when history is too short."""
    p = power.dropna()
    if p.empty:
        return None
    days = p.index.normalize().nunique()
    if days < cfg.spike_min_history_days:
        return None
    day_hour_max = p.groupby([p.index.normalize(), p.index.hour]).max()
    typical = day_hour_max.groupby(level=1).median()
    return typical.reindex(range(24)).ffill().bfill()


def detect_spikes(
    device_df: pd.DataFrame,
    cfg: Config = DEFAULT_CONFIG,
    grid: pd.DataFrame | None = None,
) -> list[AnomalyEvent]:
    if grid is None:
        grid = to_grid(device_df, cfg)
    device_id = str(device_df["device_id"].iloc[0])
    zone = grid["zone_name"].iloc[-1] if "zone_name" in grid else None
    p = grid["power"]

    hist = p.shift(1)
    med, mad = _rolling_median_mad(hist, cfg.spike_window_steps)
    scale = np.maximum(1.4826 * mad, cfg.spike_min_scale_w)
    z = (p - med) / scale
    jump = p - med

    flag = (z > cfg.spike_z_threshold) & (jump > cfg.spike_min_jump_w)

    ceiling = hourly_ceiling(p, cfg)
    if ceiling is not None:
        limit = ceiling.reindex(p.index.hour).to_numpy() * cfg.spike_hour_margin
        flag &= p.to_numpy() > limit
    flag = flag.fillna(False)

    positions = np.flatnonzero(flag.to_numpy())
    if positions.size == 0:
        return []

    groups: list[list[int]] = [[int(positions[0])]]
    for pos in positions[1:]:
        if pos - groups[-1][-1] <= cfg.spike_merge_gap_steps + 1:
            groups[-1].append(int(pos))
        else:
            groups.append([int(pos)])

    step = pd.Timedelta(cfg.resample_freq)
    events: list[AnomalyEvent] = []
    for g in groups:
        first, last = g[0], g[-1]
        seg = p.iloc[first:last + 1]
        peak = float(seg.max())
        base = float(med.iloc[first])
        ratio = peak / max(base, 50.0)
        sev = ("high" if ratio >= cfg.spike_high_ratio
               else "medium" if ratio >= cfg.spike_medium_ratio else "low")
        if ceiling is not None:
            ts = seg.idxmax()
            if peak > 2.0 * ceiling[ts.hour]:
                sev = bump(sev)
        t0, t1 = p.index[first], p.index[last] + step
        msg = (f"AI: sudden usage spike on {t0:%a %d %b} at {t0:%H:%M}: {peak:,.0f} W "
               f"({ratio:.1f}x the recent level of {base:,.0f} W).")
        events.append(AnomalyEvent(
            kind="spike", device_id=device_id, zone_name=zone,
            start=t0, end=t1, severity=sev, peak_w=peak, baseline_w=base,
            message=msg,
            details={"jump_w": round(peak - base, 1),
                     "robust_z": round(float(z.iloc[first:last + 1].max()), 1)},
        ))
    return events
