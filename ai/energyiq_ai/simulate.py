"""Synthetic EnergyIQ data for development and tests.

The real prototype meter has only just started logging, so the AI layer
needs something realistic to be built and verified against. This
generates a summer household (Oman: Fri/Sat weekend, heavy AC) with
*known* injected faults so detectors can be scored objectively.

The numbers are plausible, NOT measured. Calibrate on real data.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

START = pd.Timestamp("2026-06-01 00:00")  # a Monday


def _cycle(n: int, on: int, off: int, rng: np.random.Generator) -> np.ndarray:
    """Square wave with random phase, in samples."""
    period = on + off
    phase = int(rng.integers(0, period))
    idx = (np.arange(n) + phase) % period
    return (idx < on).astype(float)


def simulate_readings(
    device_id: str = "esp32-001",
    zone_name: str = "Whole house",
    days: int = 21,
    seed: int = 7,
    scale: float = 1.0,
    inject_faults: bool = True,
    freq_min: int = 5,
    start: pd.Timestamp = START,
) -> tuple[pd.DataFrame, dict]:
    if inject_faults and days < 21:
        raise ValueError("fault injection needs days >= 21; pass inject_faults=False")
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=days * 24 * 60 // freq_min, freq=f"{freq_min}min")
    n = len(idx)
    hour = idx.hour + idx.minute / 60.0
    dow = idx.day_of_week
    weekend = np.isin(dow, (4, 5))

    standby = 70.0
    fridge = 130.0 * _cycle(n, on=4, off=6, rng=rng)            # 40 % duty

    # AC: cycling compressor, more duty in the heat of the day / at night
    duty = np.where((hour >= 11) & (hour < 18), 0.70, 0.0)
    duty = np.where((hour >= 22) | (hour < 6), np.maximum(duty, 0.55), duty)
    duty = np.where(weekend & (hour >= 11) & (hour < 18), 0.85, duty)
    ac_on = np.zeros(n)
    block = 4  # compressor decisions every 20 min
    for b in range(0, n, block):
        ac_on[b:b + block] = float(rng.random() < duty[b])
    ac = 1100.0 * ac_on

    # human activity: morning routine and evening lights/TV/cooking
    living = np.zeros(n)
    living += np.where((hour >= 6) & (hour < 8.5), 350.0, 0.0) * (~weekend)
    living += np.where((hour >= 18) & (hour < 23), 300.0, 0.0)
    living += np.where(weekend & (hour >= 9) & (hour < 12), 250.0, 0.0)
    living += np.where((hour >= 12.5) & (hour < 14) , 450.0, 0.0)  # cooking

    blips = np.zeros(n)  # kettle/iron/etc.
    for _ in range(days * 5):
        s = int(rng.integers(0, n - 2))
        blips[s:s + int(rng.integers(1, 3))] += rng.choice([500.0, 800.0, 1100.0])

    power = (standby + fridge + ac + living + blips) * scale
    power *= rng.normal(1.0, 0.04, n)

    truth: dict = {"spikes": [], "pattern": [], "stuck": [], "creep": None}
    pf = np.clip(rng.normal(0.93, 0.01, n), 0.5, 1.0)

    if inject_faults:
        # 1) sudden spike in the afternoon (day 5, 15:20, 10 min, +3.5 kW)
        s = int((5 * 24 + 15) * 60 / freq_min + 20 / freq_min)
        power[s:s + 2] += 3500.0
        truth["spikes"].append(idx[s])
        # 2) sudden spike at night (day 12, 03:10, 15 min, +3 kW)
        s = int((12 * 24 + 3) * 60 / freq_min + 10 / freq_min)
        power[s:s + 3] += 3000.0
        truth["spikes"].append(idx[s])
        # 3) stuck-on heater overnight (day 16 02:00-07:30, +2 kW)
        s = int((16 * 24 + 2) * 60 / freq_min)
        e = int((16 * 24 + 7.5) * 60 / freq_min)
        power[s:e] += 2000.0
        truth["stuck"].append((idx[s], idx[e]))
        # 4) gradual ramp with NO sudden jump (day 19 08:00-12:00)
        s = int((19 * 24 + 8) * 60 / freq_min)
        r = int(2 * 60 / freq_min)
        h = int(2 * 60 / freq_min)
        power[s:s + r] += np.linspace(0, 1500.0, r)
        power[s + r:s + r + h] += 1500.0
        truth["pattern"].append((idx[s], idx[s + r + h]))
        # 5) standby creep from day 8 (+0.35 W per hour)
        c0 = 8 * 24 * 60 // freq_min
        creep = np.zeros(n)
        creep[c0:] = np.arange(n - c0) * (0.35 * freq_min / 60.0)
        power += creep
        truth["creep"] = idx[c0]

    power = np.clip(power, 0, None)
    voltage = rng.normal(240.0, 1.8, n)
    current = power / (voltage * pf)
    df = pd.DataFrame({
        "device_id": device_id,
        "zone_name": zone_name,
        "timestamp": idx,
        "voltage": voltage.round(2),
        "current": current.round(3),
        "power": power.round(1),
        "power_factor": pf.round(3),
    })
    return df, truth


def simulate_building(days: int = 21, seed: int = 11) -> pd.DataFrame:
    """Three zones/devices; faults only on the first."""
    a, _ = simulate_readings("esp32-001", "Living room", days, seed, 1.0, True)
    b, _ = simulate_readings("esp32-002", "Kitchen", days, seed + 1, 0.45, False)
    c, _ = simulate_readings("esp32-003", "Bedroom", days, seed + 2, 0.35, False)
    return pd.concat([a, b, c], ignore_index=True)
