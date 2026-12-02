"""Load, clean and regularise energy readings.

The AI works on Oman local time, in 5-minute steps, one device (zone) at a time.
"""
from __future__ import annotations

import re
from typing import Iterable, Mapping, Optional

import numpy as np
import pandas as pd

from .config import Config, DEFAULT_CONFIG

# Accept the column spellings used in the report and in the database.
_ALIASES = {
    "deviceid": "device_id",
    "device": "device_id",
    "zonename": "zone_name",
    "zone": "zone_name",
    "timestamp": "timestamp",
    "time": "timestamp",
    "voltage": "voltage",
    "current": "current",
    "power": "power",
    "energykwh": "energy_kwh",
    "powerfactor": "power_factor",
}
_TZ_SUFFIX = re.compile(r"(Z|[+-]\d\d:?\d\d)$")


def _norm(name: str) -> str:
    return re.sub(r"[\s_\-]+", "", str(name)).lower()


def normalise_columns(df: pd.DataFrame) -> pd.DataFrame:
    rename = {c: _ALIASES[_norm(c)] for c in df.columns if _norm(c) in _ALIASES}
    out = df.rename(columns=rename)
    return out.loc[:, ~out.columns.duplicated()]


def _has_time_zone(col: pd.Series) -> bool:
    """True if the timestamps carry a time zone (like the database's UTC '...Z')."""
    if isinstance(col.dtype, pd.DatetimeTZDtype):
        return True
    first = col.dropna()
    return bool(len(first)) and isinstance(first.iloc[0], str) and bool(_TZ_SUFFIX.search(first.iloc[0].strip()))


def to_local(ts: pd.Series, cfg: Config = DEFAULT_CONFIG) -> pd.Series:
    """UTC time -> Oman time (UTC + 4), without a time zone label."""
    utc = pd.to_datetime(ts, errors="coerce", utc=True, format="ISO8601")
    return utc.dt.tz_convert(None) + pd.Timedelta(hours=cfg.utc_offset_hours)


def to_utc_iso(local: pd.Timestamp, cfg: Config = DEFAULT_CONFIG) -> str:
    """Oman time -> UTC text for the database, e.g. 2026-12-02T10:00:00Z."""
    return (local - pd.Timedelta(hours=cfg.utc_offset_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def prepare_readings(
    raw: pd.DataFrame | Iterable[Mapping],
    cfg: Config = DEFAULT_CONFIG,
    utc_input: Optional[bool] = None,
) -> pd.DataFrame:
    """Return clean readings sorted by device and time, in Oman local time.

    * timestamps WITH a time zone (from the database) are changed to Oman time;
      timestamps without one are taken as Oman time already
    * power = voltage x current x power factor when power is missing
    * rows with a bad time or a missing / negative power are dropped
    * the same device + time twice -> kept once
    """
    df = raw.copy() if isinstance(raw, pd.DataFrame) else pd.DataFrame(list(raw))
    if df.empty:
        raise ValueError("no readings supplied")
    df = normalise_columns(df)
    if "timestamp" not in df.columns:
        raise ValueError("readings need a 'timestamp' column")

    if "power" not in df.columns:
        if {"voltage", "current"} <= set(df.columns):
            pf = (pd.to_numeric(df["power_factor"], errors="coerce").fillna(1.0)
                  if "power_factor" in df.columns else 1.0)
            df["power"] = (pd.to_numeric(df["voltage"], errors="coerce")
                           * pd.to_numeric(df["current"], errors="coerce") * pf)
        else:
            raise ValueError("readings need 'power' (or voltage and current)")

    if utc_input is None:
        utc_input = _has_time_zone(df["timestamp"])
    if utc_input:
        df["timestamp"] = to_local(df["timestamp"], cfg)
    else:
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")

    for col in ("power", "voltage", "current", "energy_kwh", "power_factor"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if "device_id" not in df.columns:
        df["device_id"] = "device-1"
    df["device_id"] = df["device_id"].astype(str)

    df = df.dropna(subset=["timestamp", "power"])
    df = df[np.isfinite(df["power"]) & (df["power"] >= 0)]
    df = df.drop_duplicates(subset=["device_id", "timestamp"], keep="last")
    df = df.sort_values(["device_id", "timestamp"]).reset_index(drop=True)
    if df.empty:
        raise ValueError("no valid readings after cleaning")
    return df


def to_grid(device_df: pd.DataFrame, cfg: Config = DEFAULT_CONFIG) -> pd.DataFrame:
    """Put ONE device's readings on a regular 5-minute grid (average per step).

    Missing steps stay empty (NaN), never filled in, so "meter offline" is
    never mistaken for real usage or real silence.
    """
    d = device_df.set_index("timestamp").sort_index()
    cols = [c for c in ("power", "voltage", "current", "power_factor") if c in d.columns]
    grid = d[cols].resample(cfg.resample_freq).mean()
    if "zone_name" in d.columns and d["zone_name"].notna().any():
        grid["zone_name"] = d["zone_name"].dropna().iloc[-1]
    return grid


def step_hours(cfg: Config = DEFAULT_CONFIG) -> float:
    return pd.Timedelta(cfg.resample_freq).total_seconds() / 3600.0


def coverage(grid: pd.DataFrame) -> float:
    """Share of the 5-minute steps that really have a reading."""
    return float(grid["power"].notna().mean()) if len(grid) else 0.0


def energy_kwh(grid: pd.DataFrame, cfg: Config = DEFAULT_CONFIG) -> pd.Series:
    """kWh used in each 5-minute step. Short gaps are bridged, long gaps count as 0."""
    p = grid["power"]
    filled = p.interpolate(limit=cfg.max_gap_steps, limit_area="inside")
    return (filled.fillna(0.0) * step_hours(cfg)) / 1000.0
