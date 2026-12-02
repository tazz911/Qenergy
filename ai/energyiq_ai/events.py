"""What the AI produces: anomalies (M2F1 / M2F2) and recommendations (M1F2 / M1F3)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

import pandas as pd

from .config import Config, DEFAULT_CONFIG
from .data import to_utc_iso

SEVERITIES = ("low", "medium", "high")


def bump(severity: str) -> str:
    return SEVERITIES[min(SEVERITIES.index(severity) + 1, 2)]


@dataclass
class AnomalyEvent:
    """One anomaly found by the AI. Times are Oman local time."""
    kind: str                    # "spike" (M2F1) | "pattern" (M2F2)
    device_id: str
    start: pd.Timestamp
    end: pd.Timestamp
    severity: str                # low | medium | high
    peak_w: float
    baseline_w: float
    message: str
    direction: str = "high"      # high | low (pattern only)
    zone_name: Optional[str] = None
    details: dict = field(default_factory=dict)

    @property
    def ratio(self) -> float:
        return self.peak_w / max(self.baseline_w, 50.0)

    def to_alert_row(self, cfg: Config = DEFAULT_CONFIG) -> dict:
        """A row for the ALERT table (Table 5). alert_type is always 'anomaly':
        overload / voltage_high / voltage_low come from the ESP32 (CAT B)."""
        return {
            "device_id": self.device_id,
            "severity": self.severity,
            "message": self.message,
            "alert_time": to_utc_iso(self.start, cfg),
        }

    def to_dict(self) -> dict:
        d = asdict(self)
        d["start"] = self.start.isoformat()
        d["end"] = self.end.isoformat()
        d["ratio"] = round(self.ratio, 2)
        return d


@dataclass
class Recommendation:
    """A tip for the user. category: 'saving' (M1F2) or 'anomaly' (M1F3)."""
    category: str
    priority: str    # high | medium | low
    title: str
    message: str
    device_id: Optional[str] = None
    zone_name: Optional[str] = None
    est_saving_kwh_month: Optional[float] = None
    evidence: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)
