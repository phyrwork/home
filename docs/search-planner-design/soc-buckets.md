# Stored-energy bucket comparison

For this 32.1536 kWh battery, the original 1% and 0.1% settings correspond to fixed energy steps of 0.321536 and 0.0321536 kWh. For example, use `SearchPlanner(energy_step=Energy(Decimal("0.321536")))`.

The recorder openings use a 12-hour forecast and the finite EV SOC assumption. A bucket contains exact energy states for the same minute. The search retains the path with the lowest accumulated cost plus its lower bound on remaining cost. The initial pass supplies the feasible schedule all variants can fall back on. The exact planner uses every distinct energy.

| Opening (UTC) | Initial pass (p) | 0.321536 kWh (p) | 0.0321536 kWh (p) | Exact (p) |
|---|---:|---:|---:|---:|
| 12 Nov 16:00 | −23.903904 | −23.903904 | −23.945018 | −23.945807 |
| 13 Nov 12:00 | −64.517695 | −64.517695 | −64.517695 | −64.517695 |
| 14 Nov 17:00 | 24.053753 | 24.053753 | 24.042241 | 70 s cutoff |
| 17 Nov 17:00 | −124.254877 | −124.254877 | −124.254877 | 70 s cutoff |
| 19 Nov 05:30 | 19.735199 | 19.735199 | 19.735199 | 19.735199 |

Lower cost is better. For the two cutoffs, the 0.321536 kWh planner's upper bounds on the possible saving from further search were 10.104p and 0.071p respectively. At 0.0321536 kWh they were 7.449p and 0.071p. These bounds include the lower bound from every discarded bucket representative. They can exceed the actual cost gap.

| Method | Single-decision solve time range | Highest completed single-decision worker peak RSS |
|---|---:|---:|
| Initial pass | 0.22–0.71 s | 36.2 MiB |
| 0.321536 kWh | 0.28–0.83 s | 32.9 MiB |
| 0.0321536 kWh | 0.26–1.09 s | 33.3 MiB |
| Exact | 0.22–37.05 s | 363.7 MiB |

Timings use the same host with concurrent jobs. Each opening ran in a forked worker after recorder ingestion. Worker high-water RSS excludes the separate parent and differs from a fresh-interpreter measurement. The exact row excludes the two interrupted workers. The bucket rows use the public planner including its cost-gap accounting.

## Rolling replay

Each decision uses the then-available forecast and the evolving simulated battery state. The operating cost includes imports, exports and wear. Closing energy is reported separately. The two short 12 November windows overlap the full evening replay.

All three methods produced the same realised cost and closing energy in each window.

| Window start (UTC) | Scored duration | Decisions per method | Realised cost | Closing house energy |
|---|---:|---:|---:|---:|
| 12 Nov 16:00 | 12 h | 754 | 295.1419p | 26.7062 kWh |
| 12 Nov 16:00 | 1 h | 62 | −19.5979p | 5.4134 kWh |
| 12 Nov 23:00 | 1 h | 62 | 14.5487p | 7.6958 kWh |
| 17 Nov 17:00 | 1 h | 61 | −47.9936p | 12.4213 kWh |

The 12-hour replay took 391 s for the initial pass, 422 s at 0.321536 kWh, and 633 s at 0.0321536 kWh. Forked replay workers peaked at 108.4, 108.4 and 107.6 MiB respectively. The full-window comparison exercised the experimental bucket implementation. The public parameter reproduced its forecast costs and transition counts on all five openings.

## Earlier heuristic search

Commit `06f3641` supplies the earlier heuristic SearchPlanner. The fixed-energy planner and that snapshot were run on the same five finite-EV recorder openings. Their internal forecast costs use different transition semantics. The earlier search evaluates event-split simulation and the current search prices minute transfers.

| Forecast opening, UTC | Heuristic (p) | 0.321536 kWh (p) | 0.0321536 kWh (p) |
|---|---:|---:|---:|
| 12 Nov 16:00 | −18.337 | −23.904 | −23.945 |
| 13 Nov 12:00 | −64.518 | −64.518 | −64.518 |
| 14 Nov 17:00 | 15.759 | 24.054 | 24.042 |
| 17 Nov 17:00 | −119.864 | −124.255 | −124.255 |
| 19 Nov 05:30 | 19.735 | 19.735 | 19.735 |

The archived recorder replay uses the same physical settlement code. On the 12 November 16:00–04:00 window the earlier heuristic realised 290.5835p, closed at 26.8173 kWh and took 138 decisions. Both energy steps realised 295.1419p, closed at 26.7062 kWh and took 754 decisions. On 17 November 17:00–18:00 the three realised costs matched at −47.9936p with 12.4213 kWh left. Current rolling results use the equivalent-width runs reported above. All five fixed-kWh opening costs and edge counts matched their saved equivalent-width runs.

### Separating forecast optimality from rolling performance

For the 12 November 16:00 opening, executing each complete schedule against the original forecast in the same event-splitting simulator gave −18.3367p for the archived heuristic, −23.9151p for the 0.321536 kWh search, and −23.9358p for the unbucketed exact search. The latter's proved minute-model cost was −23.9458p. Both minute planners opened unforced. The heuristic opened at −5 kW with a 5.466112 kWh discharge target.

In rolling replay, the original harness uses the first schedule interval's end to determine the next wakeup, subject to a one-minute minimum and earlier external events. A minute-by-minute output thus induces more decisions. Crossing the two replanning cadences on the same realised history gave the following operating costs in pence.

| Planner | Archived heuristic's 138 decision times | One-minute wakeups and external events (754 decisions) |
|---|---:|---:|
| Archived heuristic | 290.5835 | 293.8281 |
| 0.321536 kWh buckets | 294.6619 | 295.1419 |

At the archived timestamps the bucketed planner paid 6.8961p less for imports, earned 10.7098p less from exports, and incurred 0.2647p more wear. At 23:00 its cumulative cost was 19.35p lower and its stored energy was 2.563 kWh lower. By midnight it was 4.08p more expensive. That cost difference persisted to 04:00. None of the 138 bucketed decisions on this cadence certified a zero gap. The unbucketed planner was evaluated on the opening forecast only.

### Following the energy into static off-peak

The packaged heuristic reproduced the archived 138-decision trajectory. During 20:00–21:00, realised imports cost 6.6p/kWh and exports earned 12p/kWh. The heuristic mostly installed forced zero battery power, imported 0.298 kWh and exported 0.059 kWh. The bucketed search alternated ordinary drawdown and forced discharge, imported zero and exported 1.517 kWh. It had already started this hour with 0.562 kWh less stored. By 21:00 the difference had grown to 2.410 kWh.

At 23:00 both forecasts anticipated static off-peak at 23:30. The heuristic had 8.00793 kWh and installed −5 kW down to 5.466112 kWh, exporting 2.283 kWh before the boundary. The bucketed trajectory had 5.44487 kWh, already below that forced-discharge floor, and used ordinary drawdown. Both planners saw the lower current import price at 23:30:13 and started charging. To isolate the effect of opening inventory, each planner replayed 23:00–00:00 from each opening energy on the same five decision times.

| Opening energy (kWh) | Heuristic cost (p) | Bucketed cost (p) | Closing energy for both (kWh) |
|---:|---:|---:|---:|
| 8.00793 | −5.914 | −5.914 | 7.81731 |
| 5.44487 | 17.512 | 17.512 | 7.65692 |

A further 12-hour replay substituted unforced operation whenever the heuristic requested forced zero. The planner received the applied command and evolved battery state on the same 138 decision times. Its cost rose from 290.584p to 295.672p. The bucketed search cost 294.662p on those timestamps. This isolates the value of executing hold on this trajectory. A heuristic reoptimised with hold removed from its candidate set could choose different controls.

### Replay with the shared installable control set

Both planners ran again on the same 138 timestamps with unforced operation, maximum charge and maximum discharge as their available settings. The heuristic generated new schedules under this restriction. On the 12 November 16:00–04:00 window it cost 295.2438p and closed at 26.7166 kWh. The 0.321536 kWh search cost 294.6619p and closed at 26.6569 kWh. The earlier forced-zero substitution experiment above used a different decision rule.
