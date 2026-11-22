# Unlimited-EV fixed recorder backtests

All three planners use a rolling 12-hour forecast and unlimited EV headroom during forecast charging opportunities. Replans occur on the same recorded dispatch, guard, price and PV forecast revisions and half-hour meter boundaries. Each intervening scheduled control is executed. Settlement uses recorded PV, household load, EV demand and prices. The search uses a 0.321536 kWh energy step (1% of 32.1536 kWh). Operating cost includes battery wear, with no terminal inventory credit. The windows overlap.

| Window start (UTC) | Hours | Decisions each | Opening kWh | Legacy cost (p) / closing kWh | Heuristic cost (p) / closing kWh | Search cost (p) / closing kWh |
|---|---:|---:|---:|---:|---:|---:|
| 12 Nov 16:00 | 24 | 127 | 7.72 | 63.30 / 8.28 | 208.66 / 23.26 | 204.99 / 22.38 |
| 13 Nov 12:00 | 24 | 120 | 7.72 | 15.48 / 7.72 | 102.85 / 16.78 | 72.88 / 13.55 |
| 15 Nov 16:00 | 24 | 95 | 7.40 | 142.95 / 8.01 | 128.41 / 5.44 | 130.27 / 5.47 |
| 19 Nov 05:30 | 24 | 137 | 3.22 | 396.20 / 32.12 | 395.81 / 32.15 | 396.96 / 32.09 |
| 12 Nov 00:00 | 72 | 337 | 11.90 | -65.23 / 8.18 | -72.18 / 7.67 | -75.49 / 6.78 |

## Performance

Each planner-window pair ran serially in its own interpreter. Wall time covers the rolling replay after recorder ingestion. Peak RSS is the kernel high-water mark for the entire worker, including imports and recorder loading. MiB are binary megabytes.

| Window start (UTC) | Legacy s / MiB | Heuristic s / MiB | Search s / MiB |
|---|---:|---:|---:|
| 12 Nov 16:00 | 0.94 / 171.9 | 4.63 / 171.8 | 49.84 / 187.4 |
| 13 Nov 12:00 | 0.88 / 171.6 | 4.40 / 171.9 | 47.94 / 192.3 |
| 15 Nov 16:00 | 0.70 / 171.9 | 2.97 / 171.7 | 33.55 / 191.5 |
| 19 Nov 05:30 | 1.06 / 172.0 | 4.66 / 171.6 | 53.23 / 171.8 |
| 12 Nov 00:00 | 2.48 / 171.8 | 11.99 / 171.4 | 133.16 / 188.6 |

Reproduce from the repository root using the checked-in fixed fixture. The timings and peak RSS above were measured before the fixture was minimized.

```sh
PYTHONPATH=deployment/files deployment/.venv/bin/python deployment/tests/compare_infinite_ev.py
```

## Finite EV SOC comparison

The finite search assumes 75% arrival SOC. Each cell gives cost in pence and closing house energy in kWh. The legacy and unlimited columns use the same settlement trace.

| Window | Legacy | Finite EV search | Unlimited EV search |
|---|---:|---:|---:|
| split_12 | 63.30 / 8.28 | 212.12 / 23.67 | 204.99 / 22.38 |
| split_13 | 15.48 / 7.72 | 73.19 / 13.82 | 72.88 / 13.55 |
| late_15 | 142.95 / 8.01 | 126.33 / 5.47 | 130.27 / 5.47 |
| unusual_19 | 396.20 / 32.12 | 395.06 / 32.15 | 396.96 / 32.09 |
| continuous_72h | -65.23 / 8.18 | -80.68 / 6.78 | -75.49 / 6.78 |
