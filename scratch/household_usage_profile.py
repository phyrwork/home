"""Build an offline V2 effective-load profile from anonymised hourly Recorder exports.

Usage: python3 scratch/household_usage_profile.py POWER.csv COUNTERS.csv YYYY-MM-DD
Power CSV: resolution (seconds), utc (Unix interval start), meter (export-positive
branch W), dc (charge-positive battery W). Counter CSV: meter, utc, total (kWh
Recorder statistics.sum). Meter aliases: import, export, ev, pv, charge, discharge.
With --shape house-power, use the plant column (hourly House power mean, W)
to allocate each metered day across hours. house-power-plus-pv also adds roof
generation metered during that hour. The date is the local forecast date. No Home Assistant connection is required.
"""
import argparse
import csv
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import mean
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
COUNTERS = ("import", "export", "ev", "pv", "charge", "discharge")


def profile(power_file, counter_file, forecast_date, shape_source="balance"):
    totals = defaultdict(dict)
    for row in csv.DictReader(counter_file):
        totals[row["meter"]][int(row["utc"])] = float(row["total"])

    days = defaultdict(list)
    for row in csv.DictReader(power_file):
        if int(row["resolution"]) != 3600:
            continue
        stamp = int(row["utc"])
        local = datetime.fromtimestamp(stamp, LONDON)
        age = (forecast_date - local.date()).days
        if not 2 <= age <= 43:
            continue
        if any(stamp not in totals[k] or stamp - 3600 not in totals[k] for k in COUNTERS):
            continue
        imported, exported, ev, pv, charged, discharged = (
            totals[k][stamp] - totals[k][stamp - 3600] for k in COUNTERS
        )
        demand = imported - exported - ev + pv + 0.95 * discharged - charged / 0.95
        if shape_source in ("house-power", "house-power-plus-pv"):
            shape = max(0, float(row["plant"]) / 1000)
            if shape_source == "house-power-plus-pv":
                shape += pv
        else:
            dc = float(row["dc"]) / 1000
            ac = -dc * 0.95 if dc < 0 else -dc / 0.95
            shape = max(0, pv - float(row["meter"]) / 1000 + ac)
        days[local.date()].append((local.hour, demand, shape))

    bins = defaultdict(list)
    for day, hours in days.items():
        # Omit incomplete days and clock-change days from the 24-hour profiles.
        if len(hours) != 24 or len({h for h, _, _ in hours}) != 24:
            continue
        energy = sum(value for _, value, _ in hours)
        weight = sum(value for _, _, value in hours)
        if energy <= 0 or weight <= 0:
            continue
        for hour, _, shape in hours:
            bins[day.weekday() >= 5, hour].append(energy * shape / weight)

    result = {}
    for weekend, label in [(False, "weekday"), (True, "weekend")]:
        if any(not bins[weekend, h] for h in range(24)):
            raise ValueError(f"insufficient complete days for {label} profile")
        result[label] = {
            "days": len(bins[weekend, 0]),
            "hourly_kwh": [round(mean(bins[weekend, h]), 4) for h in range(24)],
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("power", type=argparse.FileType("r"))
    parser.add_argument("counters", type=argparse.FileType("r"))
    parser.add_argument("date", type=date.fromisoformat)
    parser.add_argument("--shape", choices=("balance", "house-power", "house-power-plus-pv"), default="balance")
    args = parser.parse_args()
    print(json.dumps(profile(args.power, args.counters, args.date, args.shape), indent=2))
