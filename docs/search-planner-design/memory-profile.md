# Historical backtest memory profile

These measurements use CPython 3.13.1 on arm64 macOS, the repository's deployment virtual environment, the frozen CSVs, and the local November 21 recorder snapshot. Each group runs serially in a fresh process. Independent group measurements ran concurrently, so elapsed times include machine contention.

The baseline is commit `06f3641`. The exact runs used a frozen copy of the reserve-aware bound, integer transfers and radix-packed path implementation. Its SHA-256 prefixes are `minute_search.py 6504b82d`, `minute_integer.py 878fac80`, `minute_target_bound.py 7a193283`, `minute_bound.py fbc9bffa`, `minute.py 431c6ef3` and `search.py cc4933e3`. The numerical comparisons below use only these two builds.

The supervisor samples the one child process's RSS every 50 ms and enforces wall time and memory limits outside the planner. The command wrapper reads the kernel's peak resident set size using `wait4`. The isolated solver driver reads `RUSAGE_CHILDREN` after its single worker exits. Both methods retain peak RSS for processes stopped at a limit. Values are MiB (2²⁰ bytes). The test-group measurements include Python, Home Assistant imports, pytest, data loading, simulation and search. Process high water after a cutoff describes only the completed prefix of that run. The kernel can record a higher peak than the sampled guard threshold between polls. Parallel comparison workers require a separate aggregate memory budget.

## Historical decision

The input is the 12:00 UTC decision on 13 November, at 7.716864 kWh house energy. It uses the finite EV sensitivity arm, then-known dispatches and PV forecasts, and the same physical equipment in both solvers. Shorter runs clip the end of this single request while preserving the known forecasts. The 720-minute run keeps the normal production-length forecast. “Solve” times exclude recorder ingestion. Peak RSS includes ingestion and its allocator high water.

| Horizon | Baseline solve time | Baseline RSS | Exact solve time | Exact RSS | Outcome |
| --- | ---: | ---: | ---: | ---: | --- |
| 10 min | 0.0054 s | 156.22 | 0.0057 s | 138.91 | Both completed |
| 30 min | 0.0051 s | 157.09 | 0.0077 s | 139.33 | Both completed |
| 60 min | 0.0071 s | 164.20 | 0.0530 s | 140.69 | Both completed |
| 120 min | 0.0076 s | 157.97 | 0.0591 s | 136.42 | Both completed |
| 720 min | 0.0280 s | 171.23 | 1.1122 s | 119.92 | Both completed |

Costs matched at all five horizons for this opening. Loading the archive accounts for much of the RSS variation between processes.

## Full-horizon solver workers

Each worker received only the prepared request in a fresh Python interpreter. The data-loading process stayed outside the measurement. RSS includes the worker's imports and request deserialization. The step count is the number of one-minute controls in the exact result. The “solve” column measures the search call inside the worker.

| Start UTC | Opening kWh | Baseline solve / peak MiB | Exact solve / peak MiB | Exact edges | Exact cost (£) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 12 Nov 16:00 | 7.716864 | 0.1272 s / 97.45 | 108.7165 s / 210.17 | 37,612,932 | −0.239458 |
| 13 Nov 12:00 | 7.716864 | 0.0446 s / 96.59 | 0.5914 s / 102.75 | 16,479 | −0.645177 |
| 19 Nov 05:30 | 3.215360 | 0.0296 s / 96.83 | 0.3435 s / 102.09 | 720 | 0.197352 |

All six workers completed. All exact schedules included 720 minute controls. The 12 November worker reached 10,766,986 states over the whole search. Its measured solve outlasted one minute, so it could miss the first command's deadline even without sensor or inverter latency. The two faster openings demonstrate the influence of the forecast on work for the same horizon.

A separate allocation trace of the 12 November exact worker recorded 5.33 MiB of live Python allocations 10 seconds into the instrumented solve. The largest individual sites were fraction arithmetic and scaling the bound in `minute_bound.py`. This traced run stopped at its own 30 s limit, with 100.12 MiB process peak. The uninstrumented run above covered the full solve.

## Test groups

| Group | Baseline outcome | Baseline wall / peak MiB | Exact outcome | Exact wall / peak MiB |
| --- | --- | ---: | --- | ---: |
| Combined suites | 41 passed | 806.01 s / 217.77 | Time limit | 180.06 s / 217.28 |
| Planner and CSV histories | 14 passed | 518.30 s / 162.75 | Time limit | 120.08 s / 149.62 |
| Weekly synthetic EV visits | 5 passed | 241.89 s / 160.97 | Time limit | 120.05 s / 393.11 |
| Recorder history, sampling and controls | 22 passed | 16.48 s / 216.14 | Time limit | 120.07 s / 286.98 |
| Individual 2 Nov 48h CSV case | 1 passed | 16.50 s / 149.83 | Time limit | 120.08 s / 382.05 |

The exact CSV group completed its hand-calculated case before the cutoff. The exact recorder group completed eleven tests. The EV group and the individual CSV case timed out before completing an economic comparison. The three baseline groups contain 41 distinct passing tests. The combined run measures the effect of running those groups in one interpreter.

## Reproduction

Run from the repository root. The following commands use the supervised serial worker. Lower limits are useful on memory-constrained machines. The recorder file is local and must match SHA-256 `d247c1c1e1857d299f1570655d6c069d05028735162e3a3130c4d30fe702f9c7`.

```sh
repo=$PWD
py="$repo/deployment/.venv/bin/python"
profiler="$repo/deployment/tools/profile_backtests.py"
probe="$repo/deployment/tools/profile_planning_request.py"
export PYTHONPATH="$PWD/deployment/files:$PWD/deployment/tests"
"$py" "$profiler" --seconds 60 --mib 512 -- "$py" "$probe" 2026-11-13T12:00:00+00:00 --minutes 720
"$py" "$probe" 2026-11-12T16:00:00+00:00 --isolate-solver --seconds 300 --mib 768
"$py" "$probe" 2026-11-13T12:00:00+00:00 --isolate-solver --seconds 300 --mib 768
"$py" "$probe" 2026-11-19T05:30:00+00:00 --isolate-solver --seconds 300 --mib 768
"$py" "$probe" 2026-11-12T16:00:00+00:00 --isolate-solver --seconds 30 --mib 512 --allocation-snapshot-seconds 10
```

For the baseline, run the same external profiler and probe against a clean export. The Python virtual environment is shared. The combined suite contains all three groups below. The single CSV is also part of the broader CSV group.

```sh
baseline=$(mktemp -d)
git archive 06f3641 | tar -x -C "$baseline"
cp deployment/tests/fixtures/planner_history/recorder/2026-11-21.jsonl.gz "$baseline/deployment/tests/fixtures/planner_history/recorder/"
cd "$baseline"
export PYTHONPATH="$PWD/deployment/files:$PWD/deployment/tests"
```

For each tree, run each command separately. The baseline uses 1800 s for the combined suite, 1200 s for CSV and 900 s for the EV and recorder groups, all with a 1024 MiB budget. The exact limits below prevent a long first search from exhausting the machine.

```sh
"$py" "$profiler" --seconds 180 --mib 512 -- "$py" -m pytest -q deployment/tests/test_planner_backtests.py deployment/tests/test_ev_forecast_backtests.py deployment/tests/test_recorder*.py
"$py" "$profiler" --seconds 120 --mib 512 -- "$py" -m pytest -q deployment/tests/test_planner_backtests.py
"$py" "$profiler" --seconds 120 --mib 512 -- "$py" -m pytest -q deployment/tests/test_ev_forecast_backtests.py
"$py" "$profiler" --seconds 120 --mib 512 -- "$py" -m pytest -q deployment/tests/test_recorder*.py
"$py" "$profiler" --seconds 120 --mib 512 -- "$py" -m pytest -q 'deployment/tests/test_planner_backtests.py::test_recorder_history[2026-10-30-2026-11-02T05:30-48-89.0681-2.7981-0.0316]'
```

The rolling replays continue to score actual commands through the event-splitting physical simulator. Minute-domain predicted cost and measured replay cost can differ, particularly when a forced command reaches its target during a minute. The physical simulator can resume ordinary drawdown during the remainder. Equality of a minute-domain bound and its minimum certifies that modeled schedule only.
