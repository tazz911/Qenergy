"""The whole AI in one call: readings in -> analysis, anomalies, tips out.

    readings -> clean (Oman time, 5-min steps) -> for each zone:
        M1F1 analyze_consumption   (how this zone uses energy)
        M2F1 detect_spikes         (sudden jumps)
        M2F2 detect_patterns       (Isolation Forest: unusual hours)
    -> M1F2 + M1F3 generate_recommendations
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional

import pandas as pd

from .analysis import ConsumptionProfile, analyze_consumption
from .config import Config, DEFAULT_CONFIG
from .data import prepare_readings, to_grid
from .events import AnomalyEvent, Recommendation
from .pattern import detect_patterns
from .recommender import generate_recommendations
from .spike import detect_spikes


@dataclass
class Report:
    profiles: list[ConsumptionProfile] = field(default_factory=list)
    spikes: list[AnomalyEvent] = field(default_factory=list)
    patterns: list[AnomalyEvent] = field(default_factory=list)
    recommendations: list[Recommendation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    cfg: Config = DEFAULT_CONFIG

    @property
    def anomalies(self) -> list[AnomalyEvent]:
        return sorted(self.spikes + self.patterns, key=lambda e: e.start)

    def alert_rows(self, since: Optional[pd.Timestamp] = None) -> list[dict]:
        """Rows for the ALERT table. Only anomalies that started at or after
        `since` (Oman time); low "less than usual" patterns are not alerts."""
        evs = [e for e in self.anomalies if not (e.kind == "pattern" and e.direction == "low")]
        if since is not None:
            evs = [e for e in evs if e.start >= since]
        return [e.to_alert_row(self.cfg) for e in evs]

    def to_dict(self) -> dict:
        return {
            "profiles": [p.to_dict() for p in self.profiles],
            "anomalies": [e.to_dict() for e in self.anomalies],
            "recommendations": [r.to_dict() for r in self.recommendations],
            "notes": self.notes,
        }


def run_pipeline(
    readings: pd.DataFrame | Iterable[Mapping],
    cfg: Config = DEFAULT_CONFIG,
    utc_input: Optional[bool] = None,
) -> Report:
    df = prepare_readings(readings, cfg, utc_input)
    report = Report(cfg=cfg)

    for device_id, d in df.groupby("device_id", sort=True):
        d = d.reset_index(drop=True)
        grid = to_grid(d, cfg)
        name = grid["zone_name"].iloc[-1] if "zone_name" in grid else device_id
        try:
            profile = analyze_consumption(d, cfg, grid)
        except ValueError as exc:
            report.notes.append(str(exc))
            continue
        report.profiles.append(profile)
        if not profile.complete_days:
            report.notes.append(
                f"{name}: no complete day of readings yet (the meter must send for most of a "
                "day), so the daily numbers use partial days.")

        report.spikes += detect_spikes(d, cfg, grid)
        pr = detect_patterns(d, cfg, grid)
        report.patterns += pr.events
        if not pr.ran:
            report.notes.append(f"{name}: {pr.note}")

    report.recommendations = generate_recommendations(report.profiles, report.anomalies, cfg)
    return report
