"""Compare paired cumulative replay CSVs in pence without resetting either policy."""

import csv
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path


def checkpoints(path: Path) -> dict[datetime, tuple[Decimal, Decimal, Decimal, Decimal]]:
    """Read cumulative import expense, export revenue, wear and closing energy."""
    with path.open() as stream:
        return {
            datetime.fromisoformat(row["at"]): (
                Decimal(row["import_gbp"]), Decimal(row["export_gbp"]),
                Decimal(row["wear_gbp"]), Decimal(row["battery_kwh"]),
            ) for row in csv.DictReader(stream)
        }


def compare(legacy: Path, candidate: Path) -> None:
    """Report savings at fixed horizons and rolling extrema with inventory changes."""
    baseline, other = checkpoints(legacy), checkpoints(candidate)
    if not baseline or baseline.keys() != other.keys():
        raise ValueError("paired checkpoints differ")
    saving, inventory = {}, {}
    for t, (imports, exports, wear, energy) in baseline.items():
        other_imports, other_exports, other_wear, other_energy = other[t]
        saving[t] = 100 * (imports - other_imports + other_exports - exports + wear - other_wear)
        inventory[t] = other_energy - energy
    start, end = min(saving), max(saving)
    duration = (end - start) / timedelta(hours=1)
    if duration <= 0 or inventory[start] != 0:
        raise ValueError("comparison requires a common opening energy and positive duration")
    print(f"Average saving {saving[end] * 24 / Decimal(str(duration)):+.2f}p/day")
    for hours in sorted({24, 36, 48, 72, duration}):
        t = start + timedelta(hours=hours)
        if t in saving:
            print(f"{hours:g}h {saving[t]:+.2f}p {inventory[t]:+.2f} kWh")
    convergence = next((t for t in sorted(saving) if t >= start + timedelta(days=1)
                        and abs(inventory[t]) <= Decimal(".321536")), None)
    if convergence:
        print(f"First inventory match after 24h {convergence} {saving[convergence]:+.2f}p")
    for hours in (24, 72):
        width = timedelta(hours=hours)
        windows = [(value - saving[t - width], t) for t, value in saving.items() if t - width in saving]
        matched = [(delta, t) for delta, t in windows
                   if max(abs(inventory[t - width]), abs(inventory[t])) <= Decimal(".321536")]
        if matched:
            delta, t = min(matched)
            print(f"{hours}h worst with matched inventories ending {t} {delta:+.2f}p"
                  f" ({len(matched)} of {len(windows)} windows matched)")
        if windows:
            for label, (delta, t) in (("worst", min(windows)), ("best", max(windows))):
                print(f"{hours}h {label} ending {t} {delta:+.2f}p "
                      f"energy difference {inventory[t - width]:+.2f} to {inventory[t]:+.2f} kWh")


if __name__ == "__main__":
    compare(Path(sys.argv[1]), Path(sys.argv[2]))
