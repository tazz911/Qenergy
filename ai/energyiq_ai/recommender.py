"""M1F2 + M1F3 - Recommendations.

M1F2  Generate energy-saving recommendations  -> from the M1F1 analysis
M1F3  Personalized tips based on anomalies    -> from the M2F1 / M2F2 anomalies

A clear rule engine on purpose: each tip says WHY it was given (evidence),
nothing is made up by a language model, and kWh savings are estimates.
"""
from __future__ import annotations

from collections import defaultdict

from .analysis import ConsumptionProfile
from .config import Config, DEFAULT_CONFIG
from .events import AnomalyEvent, Recommendation

_ORDER = {"high": 0, "medium": 1, "low": 2}


def _label(zone: str | None, device_id: str | None) -> str:
    return zone or device_id or "your home"


def _is_night(hour: int) -> bool:
    return hour >= 22 or hour < 6


# ------------------------------------------------------------------- M1F2
def saving_tips(p: ConsumptionProfile, cfg: Config = DEFAULT_CONFIG) -> list[Recommendation]:
    """Energy-saving tips from one zone's consumption analysis."""
    tips: list[Recommendation] = []
    label = _label(p.zone_name, p.device_id)

    if p.baseload_share >= cfg.standby_high_share:
        saving = round(p.baseload_w * cfg.standby_reduction_fraction * 24 * 30 / 1000, 1)
        tips.append(Recommendation(
            category="saving", priority="medium", device_id=p.device_id, zone_name=p.zone_name,
            title=f"High standby use - {label}",
            message=(f"Devices that are always on use about {p.baseload_w:,.0f} W, "
                     f"{p.baseload_share * 100:.0f}% of this zone's daily energy. Switch off TVs, "
                     "chargers and set-top boxes at the wall or use smart plugs, and unplug "
                     "devices you rarely use."),
            est_saving_kwh_month=saving,
            evidence={"baseload_w": p.baseload_w, "baseload_share": p.baseload_share}))

    if p.trend_pct is not None and p.trend_pct >= cfg.rising_trend_pct:
        tips.append(Recommendation(
            category="saving", priority="medium", device_id=p.device_id, zone_name=p.zone_name,
            title=f"Usage is going up - {label}",
            message=(f"{label} now uses {p.trend_pct:.0f}% more per day than at the start of the "
                     "period. Look for a new appliance, a lower AC setting or devices left on."),
            evidence={"trend_pct": p.trend_pct}))

    if (p.weekday_avg_kwh and p.weekend_avg_kwh
            and p.weekend_avg_kwh >= cfg.weekend_ratio * p.weekday_avg_kwh):
        tips.append(Recommendation(
            category="saving", priority="low", device_id=p.device_id, zone_name=p.zone_name,
            title=f"Weekend usage is much higher - {label}",
            message=(f"{label} uses {p.weekend_avg_kwh:.1f} kWh on Friday/Saturday versus "
                     f"{p.weekday_avg_kwh:.1f} kWh on weekdays. Spread heavy chores over the week "
                     "and do not cool empty rooms all day."),
            evidence={"weekday_kwh": p.weekday_avg_kwh, "weekend_kwh": p.weekend_avg_kwh}))

    if p.avg_daily_kwh > 0:
        tips.append(Recommendation(
            category="saving", priority="low", device_id=p.device_id, zone_name=p.zone_name,
            title=f"Busiest time is around {p.peak_hour:02d}:00 - {label}",
            message=(f"{label} uses the most power around {p.peak_hour:02d}:00 "
                     f"(about {max(p.hourly_profile_w):,.0f} W on average). Check what runs then: "
                     "set the AC 1-2 degrees higher, clean its filter and keep doors and windows "
                     "closed while cooling."),
            evidence={"peak_hour": p.peak_hour, "peak_hour_avg_w": max(p.hourly_profile_w)}))
    return tips


# ------------------------------------------------------------------- M1F3
def anomaly_tips(events: list[AnomalyEvent], cfg: Config = DEFAULT_CONFIG) -> list[Recommendation]:
    """A personal tip for each important anomaly the AI found."""
    tips: list[Recommendation] = []
    spikes = [e for e in events if e.kind == "spike"]
    patterns = [e for e in events if e.kind == "pattern" and e.direction == "high"]

    # the same spike at the same hour on several days = a routine to fix
    by_dev_hour: dict[tuple, list[AnomalyEvent]] = defaultdict(list)
    for e in spikes:
        by_dev_hour[(e.device_id, e.start.hour)].append(e)
    recurring = set()
    for (dev, hour), evs in by_dev_hour.items():
        days = {e.start.normalize() for e in evs}
        if len(days) >= cfg.recurring_spike_min_days:
            recurring.update(id(e) for e in evs)
            e0 = evs[0]
            tips.append(Recommendation(
                category="anomaly", priority="medium", device_id=dev, zone_name=e0.zone_name,
                title=f"Spike again and again around {hour:02d}:00",
                message=(f"Sudden spikes hit {_label(e0.zone_name, dev)} around {hour:02d}:00 on "
                         f"{len(days)} different days (up to {max(e.peak_w for e in evs):,.0f} W). "
                         "A heavy appliance probably starts at that time. Put it on a timer or "
                         "do not run it together with other heavy loads."),
                evidence={"days": len(days), "hour": hour}))

    for e in sorted((x for x in spikes if id(x) not in recurring),
                    key=lambda x: (_ORDER[x.severity], -x.start.value))[:3]:
        if e.severity == "low":
            continue
        extra = (" It happened at night, so check for a heater, pump or AC that switched on by itself."
                 if _is_night(e.start.hour) else
                 " If you were not using a heavy appliance (AC, water heater, oven), check what "
                 "was switched on.")
        tips.append(Recommendation(
            category="anomaly", priority=e.severity, device_id=e.device_id, zone_name=e.zone_name,
            title=f"Sudden spike on {e.start:%a %d %b} at {e.start:%H:%M}",
            message=(f"Usage jumped to {e.peak_w:,.0f} W ({e.ratio:.1f}x the normal level).{extra} "
                     "If it happens again with nothing obvious running, ask an electrician to "
                     "check the wiring or the appliance."),
            evidence=e.to_dict()))

    for e in sorted(patterns, key=lambda x: (_ORDER[x.severity], -x.start.value))[:3]:
        if e.severity == "low":
            continue
        hours = e.details.get("hours", 1)
        excess = max(e.details["mean_w"] - e.details["expected_w"], 0) * hours / 1000
        if excess < cfg.min_tip_excess_kwh:
            continue
        what = ("Night usage was far above normal" if _is_night(e.start.hour)
                else "Usage was well above normal for this time of day")
        tips.append(Recommendation(
            category="anomaly", priority=e.severity, device_id=e.device_id, zone_name=e.zone_name,
            title=f"Unusual usage on {e.start:%a %d %b}, {e.start:%H:%M}-{e.end:%H:%M}",
            message=(f"{what}: about {excess:.1f} kWh more than usual in {hours} hour(s). Check "
                     "for an appliance left on (heater, AC set too low, water pump, iron) or a "
                     "faulty thermostat."),
            evidence={**e.details, "excess_kwh": round(excess, 2)}))
    return tips


def generate_recommendations(
    profiles: list[ConsumptionProfile],
    events: list[AnomalyEvent],
    cfg: Config = DEFAULT_CONFIG,
) -> list[Recommendation]:
    tips: list[Recommendation] = anomaly_tips(events, cfg)
    for p in profiles:
        tips += saving_tips(p, cfg)
    seen, unique = set(), []
    for t in tips:
        key = (t.title, t.device_id)
        if key not in seen:
            seen.add(key)
            unique.append(t)
    unique.sort(key=lambda t: (_ORDER[t.priority], -(t.est_saving_kwh_month or 0)))
    return unique[:cfg.max_recommendations]
