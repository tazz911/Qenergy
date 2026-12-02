"""Run the AI from the command line (no app, no database needed).

    python -m energyiq_ai.cli --demo                      simulated 3-zone house
    python -m energyiq_ai.cli --csv readings.csv          your own CSV export
"""
from __future__ import annotations

import argparse
import json
import sys

import pandas as pd

from .pipeline import Report, run_pipeline
from .simulate import simulate_building


def summarise(r: Report) -> str:
    out = ["M1F1 - Consumption analysis:"]
    for p in r.profiles:
        out.append(f"  [{p.zone_name or p.device_id}] {p.avg_daily_kwh} kWh/day over {p.days} day(s), "
                   f"busiest hour {p.peak_hour:02d}:00, always-on {p.baseload_w:.0f} W")
    out.append(f"\nM2F1 + M2F2 - Anomalies: {len(r.spikes)} spike(s), {len(r.patterns)} unusual pattern(s)")
    for e in r.anomalies:
        out.append(f"  - {e.severity.upper():6} {e.kind:7} {e.zone_name or e.device_id}: {e.message}")
    out.append(f"\nM1F2 + M1F3 - Recommendations ({len(r.recommendations)}):")
    for i, t in enumerate(r.recommendations, 1):
        sav = f"  (~{t.est_saving_kwh_month} kWh/month)" if t.est_saving_kwh_month else ""
        out.append(f"  {i}. [{t.priority}] {t.title}{sav}\n     {t.message}")
    if r.notes:
        out.append("\nNotes:")
        out += [f"  - {n}" for n in r.notes]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="energyiq_ai")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", help="CSV with timestamp and power (or voltage + current)")
    src.add_argument("--demo", action="store_true", help="use simulated 3-zone data")
    ap.add_argument("--json", help="also write the full result to this file")
    args = ap.parse_args(argv)

    df = simulate_building() if args.demo else pd.read_csv(args.csv)
    report = run_pipeline(df)
    print(summarise(report))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report.to_dict(), fh, indent=2, default=str)
        print(f"\nFull result written to {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
