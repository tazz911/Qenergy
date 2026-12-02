"""M1F1 - Analyze user consumption patterns.

For each zone it works out: kWh per day, weekdays vs weekend, the average
power for every hour of the day, the busiest hour, the always-on
(standby) level and whether usage is going up.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

import pandas as pd

from .config import Config, DEFAULT_CONFIG
from .data import coverage, energy_kwh, step_hours, to_grid


@dataclass
class ConsumptionProfile:
    device_id: str
    zone_name: Optional[str]
    days: int                       # days used for the daily numbers
    complete_days: bool             # False = only partial days were available
    coverage: float                 # share of 5-minute steps that have a reading
    total_kwh: float
    avg_daily_kwh: float
    weekday_avg_kwh: Optional[float]
    weekend_avg_kwh: Optional[float]
    hourly_profile_w: list[float]   # average power for each hour 0..23 (Oman time)
    peak_hour: int                  # busiest hour of the day
    baseload_w: float               # always-on level (lowest usual level each day)
    baseload_share: float           # always-on energy / all energy
    trend_pct: Optional[float]      # last 7 days vs first 7 days (needs 14 days)
    daily_kwh: dict = field(default_factory=dict)   # "YYYY-MM-DD" -> kWh

    def to_dict(self) -> dict:
        return asdict(self)


def daily_baseload(grid: pd.DataFrame) -> pd.Series:
    """5th percentile of power each day: what is left when fridge / AC cycle off."""
    return grid["power"].groupby(grid.index.normalize()).quantile(0.05).dropna()


def analyze_consumption(
    device_df: pd.DataFrame,
    cfg: Config = DEFAULT_CONFIG,
    grid: pd.DataFrame | None = None,
) -> ConsumptionProfile:
    if grid is None:
        grid = to_grid(device_df, cfg)
    device_id = str(device_df["device_id"].iloc[0])
    zone = grid["zone_name"].iloc[-1] if "zone_name" in grid else None

    e = energy_kwh(grid, cfg)
    per_day = int(round(24 / step_hours(cfg)))
    day_key = grid.index.normalize()
    day_count = grid["power"].groupby(day_key).count()
    good_days = day_count[day_count >= cfg.min_day_coverage * per_day].index
    complete = len(good_days) > 0
    if not complete:
        # New meter / short tests: use what there is, and say so.
        good_days = day_count[day_count > 0].index
    if len(good_days) == 0:
        raise ValueError(f"{device_id}: no readings to analyse")

    mask = pd.Series(day_key.isin(good_days), index=grid.index)
    e_good = e[mask]
    p_good = grid["power"][mask]
    daily = e_good.groupby(e_good.index.normalize()).sum()
    if complete:
        # a complete day with a few missing readings is scaled up to 24 h
        daily = daily * (per_day / day_count.loc[daily.index])

    is_weekend = pd.Series(daily.index.day_of_week, index=daily.index).isin(cfg.weekend_days)
    wk, we = daily[~is_weekend], daily[is_weekend]

    hourly = (p_good.groupby(p_good.index.hour).mean()
              .reindex(range(24)).interpolate().bfill().ffill().fillna(0.0))

    base = daily_baseload(grid[mask])
    baseload_w = float(base.median()) if len(base) else 0.0
    avg_daily = float(daily.mean())
    if complete:
        baseload_share = (baseload_w * 24 / 1000) / avg_daily if avg_daily > 0 else 0.0
    else:
        # partial days: compare with the hours the meter really sent readings
        seen_hours = float(p_good.notna().sum()) * step_hours(cfg)
        seen_kwh = float(e_good.sum())
        baseload_share = (baseload_w * seen_hours / 1000) / seen_kwh if seen_kwh > 0 else 0.0
    baseload_share = min(baseload_share, 1.0)

    trend = None
    if complete and len(daily) >= 14:
        first, last = daily.iloc[:7].mean(), daily.iloc[-7:].mean()
        if first > 0:
            trend = float((last - first) / first * 100)

    return ConsumptionProfile(
        device_id=device_id, zone_name=zone, days=len(daily), complete_days=complete,
        coverage=round(coverage(grid), 3),
        total_kwh=round(float(daily.sum()), 3),
        avg_daily_kwh=round(avg_daily, 3),
        weekday_avg_kwh=round(float(wk.mean()), 2) if complete and len(wk) else None,
        weekend_avg_kwh=round(float(we.mean()), 2) if complete and len(we) else None,
        hourly_profile_w=[round(float(v), 1) for v in hourly.to_numpy()],
        peak_hour=int(hourly.idxmax()),
        baseload_w=round(baseload_w, 1),
        baseload_share=round(baseload_share, 3),
        trend_pct=None if trend is None else round(trend, 1),
        daily_kwh={d.strftime("%Y-%m-%d"): round(float(v), 3) for d, v in daily.items()},
    )
