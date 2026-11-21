# Search planner design council

Investigation baseline: `a735581`. The scope is a deterministic schedule for one supplied forecast. Minimise the sum of grid import × import price, minus grid export × export price, plus AC battery discharge / discharge efficiency × wear per stored kWh. Use the forecast applicable to each simulator transition. Every feasible terminal state has continuation cost zero. The benchmark reports opening and closing inventory and terminal shortfall in kWh. We introduce no required SOC at 05:30. Any configured restriction on forced export, including a household reserve, must have an explicit feasibility predicate applied identically to the search, oracle and benchmark incumbents. The simulator's physical floor and target release govern ordinary drawdown. Clarify the strategy's required reserve calculation before production comparisons; the legacy strategy's derived deadlines are not implicit constraints of the optimizer.

## Chosen approach

Use a chronological state-space search for **feasible schedules**, with a separately checked lower bound on remaining operating cost. On a declared finite control domain the reference algorithm is a shortest path on an acyclic graph. A continuous-energy Bellman relaxation can supply much stronger bounds and candidate schedules. The relaxation is an aid to search; using it as the plant or silently accepting its minimum would lose installation and timing semantics.

1. Start at the horizon start with the observed battery and EV energies, supplied equipment, forecasts and charging windows. Use the installed-power observation or previous schedule as a candidate seed where appropriate. The current cost model has no switching charge or ramp delay. An identical request needs no private continuation state. Partition the environment at tariff, load, PV, permission, EV availability and settlement changes. These times describe conditions, not an exhaustive set of command starts.
2. A vertex is a **fresh command boundary**, with the full exact `SimulationState` (time, house energy, EV energy or absence, qualification expiry). An edge installs one legal command through a specified later boundary and scores all rows returned by `Simulator.step`. Include unforced, forced zero, and signed powers with an installable directional target. Respect target range offsets and gaps, capacity, charge permission and asymmetric efficiencies. A new command can release or rearm differently from continuing an old command. Store original edge intervals; final replay must reproduce the candidate's costs and controls. If an implementation branches *inside* a continuing command it must carry the active command and release latch.
3. Seed an upper bound with an admissible simulator-replayed legacy or unforced schedule for **this request**. Search chronological layers, retaining the least prefix cost at each identical state and command boundary. Keep a predecessor and use deterministic ties. Define row-charge arithmetic once: for the proof, sum the defined row contributions exactly across edges, including a specified division convention for wear. Reconcile against the benchmark's Decimal arithmetic before claiming equivalence. An in-menu optimum requires an in-menu incumbent; an out-of-menu legal legacy schedule can bound the unrestricted problem but cannot prune the finite reference search. Negative edges are valid. Extra stored energy can be a liability at negative import prices, so SOC ordering alone establishes no dominance. Replay whole schedules before using them as upper bounds.
4. Generate candidate switches forward at physical events and backward from useful future endpoints. Candidate modes include holding, natural draw, extrema, the grid-neutral power, and adjustable powers to hit an energy at a boundary. Include repeated alternating legs within flat-price intervals. The finite-domain reference enumerates every admissible command over every pair of allowed command timestamps, including all supported powers and directional targets in its declared alphabet. This gives an exact finite-domain oracle by path/schedule correspondence. The interface currently supplies no power increment or minimum command cadence. Forecast boundaries, a target lattice and an arbitrary power/time grid do not prove unrestricted completeness.
5. For a suffix lower bound, use constant-condition slabs. With signed battery AC power p and net household demand n, grid power is n+p. Its economic rate is piecewise linear with a kink at p=-n. Stored-energy velocity has a kink at zero because the two efficiencies differ; apply wear only to discharged stored energy. Form the lower convex envelope of feasible (velocity, cost rate) breakpoints, allowing time sharing and relaxing target reachability and intra-slab ordering. Propagate piecewise-linear energy/cost envelopes across slabs by min-plus convolution with storage bounds at boundaries. Equivalently check a continuation potential satisfying V(before) ≤ edge cost + V(after) everywhere and V(terminal) ≤ 0. A successful check must cover entire feasible cells. Testing samples or accepting a numerical solver's estimate is insufficient. Interpret any witness suggested by the relaxation as an ordered, installable schedule and reprice via the simulator.
6. Prune only with a bound proved admissible for the same semantics. Equality of replayed upper bound and validated global lower bound certifies an instance. A strict gap calls for refining time, power, state/target barriers and mode order, or subdividing the feasible domain with covering branches. Candidate-only enrichment never proves completeness. Maintain a feasible incumbent and explicit bound scope. Use certified outward arithmetic or exact comparison under a specified cost definition. Do not claim global optimality at a floating-point tolerance. Where a complete bounded search or checked equality is unavailable, report the limitation; returning an approximate production plan would require a separate decision. No assumption that refinement always closes the gap in finite practical time.

## Simulator equivalence is a gate

Under the intended physics, household control cannot affect EV charge demand. At the investigation baseline the Decimal simulator was **not partition invariant**: the original verification reproduced a 2 kWh difference in permitted household charging after inserting a six-microsecond split in an otherwise identical hold. Precomputing one EV trace or dropping EV state could exclude legal simulator paths. Initially use full states and whole-command edges. Before relying on a scalar-energy bound in EV cases, either implement and verify canonical, partition-independent EV timing for both simulator and planner, or conservatively cover all reachable EV/qualification histories in the bound. The same obligation applies to microsecond ceiling, clipped final transfers, sign changes within averaged rows, Decimal arithmetic and origins below the operating floor. An optimistic enlargement is usable only after validating the direction of the bound for signed prices. A continuous ideal-model bound without this bridge cannot prune the committed simulator or certify its optimum.

## Initial verification and prototype gates

Run `python3.11 docs/search-planner-design/verify.py` from the repository root. The experiment has no solver dependency. Its envelope propagation uses rational arithmetic; its witness oracle enumerates and prices schedules using the committed simulator. The simple exact intersections are evidence for the design, not a general Decimal equivalence proof.

| Check | Result |
| --- | --- |
| Horizon ends at 05:30, empty 1 kWh battery, 7p charge, no load | Minimum £0; leaving it empty is optimal |
| Same start, another half hour of 2 kW demand at 40p | Minimum £0.07; full at 05:30 supplies the subsequent 1 kWh |
| Surplus PV, negative export price | Grid-neutral +1 kW wins at £0 with a 2 kW maximum |
| 1 h, 0.25 kWh initially full, 1 kW, buy 1p/sell 10p | 6,561 restricted schedules searched, replay equals £−0.05875 bound; interior cycling matters |
| Only zero installable charge ceiling | £0.07 relaxed versus £0.40 attainable; £0.33 gap must survive |
| Same EV hold with an extra six-microsecond cut | Baseline: 0 versus 2 kWh. After the EV integration fix: 0 in both runs |
| Full-state command-edge DP versus independent enumeration of every segmentation and command assignment | All 180 schedules covered; minimum £−0.035. Continuing vs reinstalling a released command yields 0 vs 0.5 kWh |

Before production, verify the rectangular/tick arithmetic against independently scored signed-price cases, non-unit efficiency and wear, below-floor starts, arbitrary target offsets and clock rounding; scale from tiny exact oracles to the nine offline backtests. Measure reached states, candidate/control counts, gap, time and memory per request, including changing lookahead in the recorder-backed replays. Keep design certificates, finite-domain optima, and backtest scores distinct. No production search or deployment is part of this investigation.

## Council decision

All seven authors reviewed the synthesis and agreed to it. Their independent proposals are retained as `proposal.md` on branches `codex/search-council-1` through `codex/search-council-7`. These are research alternatives; this document records the collective decision.

| Member | Contribution carried into the decision |
| --- | --- |
| 1 | Two-sided bounds and the experimentally reproduced EV partition counterexample |
| 2 | Repeated cycling within a constant cell and exhaustive verification against its analytic bound |
| 3 | Grid-neutral intermediate power and the limitations of time-shared relaxation |
| 4 | Independently checked continuation potentials; explicit distinction between a candidate set and a covering bound |
| 5 | Equality certificates, signed tariffs, and a falsifiable overnight example |
| 6 | Induction over whole-command graph edges and full command-segmentation oracle |
| 7 | Finite-menu controls as incumbent seeds, deterministic ties and explicit search-budget diagnostics |

The review resolved two scope questions. A legacy seed is eligible to prune only the domain for which it is feasible, and command-edge costs must use a defined additive accumulation rule. Initial agreement covers the design and small verification cases. Practical unrestricted search latency, a conservative conversion between ideal and simulator bounds, and commissioning support for forced zero remain to be demonstrated.

The simulator now carries the exact remainder of EV stored energy across house-control boundaries and rounds the EV completion time up to the first representable microsecond. The regression covers completion one microsecond before, exactly at, and one microsecond after settlement. The broader bound-equivalence gate still applies.

## Implemented planner

`SearchPlanner().search(request)` returns a replayed schedule, its operating cost in GBP, a lower bound where available, and the difference between them. A zero gap proves optimality for the reported domain. With a positive gap the true minimum lies between the bound and the replay cost. The gap applies to one forecast and starting state.

`SearchPlanner(domain=ControlDomain(...)).plan(request)` searches every segmentation and command in the supplied menu. It retains the cheapest prefix for each identical full simulator state at a command boundary. This supports exhaustive verification on small instances. Even the binary decision of switching or continuing at every microsecond over 12 hours has over 43 billion potential switch instants.

With unrestricted controls the planner first propagates an exact rational, piecewise-linear cost frontier over stored battery energy. Changes in price, site flows, EV activity and permission determine the time intervals. Backtracking that frontier supplies signed powers and switching times, including grid-neutral power and cycling inside a single price interval. The planner converts these to installable targets and compares complete simulator replays with unforced and hold schedules. Forced discharge requires a target at or above the minimum energy plus the reserve margin. Once released, unforced demand following may draw down to the physical minimum.

The reconstructed schedule has a 512-command budget. When the best replay exceeds the ideal model's cost by more than £0.0001, a second search explores up to 120 additional simulator edges by default. It explores alternative targets, powers and both forward and backward switching times. A final local search tests replacements for each of the first eight commands, in order. It preserves subsequent switching times, replays the complete resulting schedule, and accepts cheaper schedules. The options are hold, unforced, maximum charge or maximum discharge with a legal target. These budgets affect witness discovery. The separate lower-bound calculation accounts for Decimal rounding and event timing and falls back to a more permissive physical bound outside its documented parameter range.

By default `plan(request)` requires a zero gap. Callers can supply an absolute tolerance in GBP, e.g. `SearchPlanner(max_cost_gap=Fraction(1, 100))` for a one-penny guarantee. If the guarantee cannot be met, the planner raises `PlanningRequestError`. The recorder comparison evaluates search candidates and records their certificate gaps separately from operating cost. Terminal inventory has zero reward in the search. The backtest ranks realised operating cost and reports opening energy, closing energy and terminal shortfall separately.

### Offline comparison

Both planners see a rolling 12-hour forecast through the scoring cutoff. Only actions realised through the cutoff contribute to operating cost. The synthetic evening scenarios continue with 12 hours of peak import at 30p/kWh, export at 15p/kWh, 0.8 kW house load and 0.25 kW PV. The hand-calculated two-hour example checks finite-horizon arithmetic and is excluded from the comparison. Positive savings mean search was cheaper. Closing energy shows how much inventory each run carries forward. The November periods overlap.

| Scenario | Legacy cost (£) | Search cost (£) | Search saving (£) | Closing kWh, legacy / search |
| --- | ---: | ---: | ---: | ---: |
| Evening dispatch | 1.9032 | 1.8074 | 0.0958 | 23.9876 / 24.0000 |
| EV finishes early | 0.8257 | 0.6591 | 0.1666 | 23.9265 / 24.0000 |
| 2026-11-02T05:30 | 2.7981 | 2.5400 | 0.2580 | 32.1220 / 28.9479 |
| 2026-11-10T05:30 | 2.0878 | 1.4068 | 0.6811 | 32.0475 / 32.1536 |
| 2026-11-16T05:30 | 0.7062 | 0.6478 | 0.0585 | 32.0885 / 32.1536 |
| 2026-11-17T05:30 | 1.3415 | 1.2968 | 0.0447 | 32.0885 / 32.1536 |
| 2026-11-18T05:30 | 0.1123 | 0.0784 | 0.0338 | 32.0885 / 32.1536 |
| 2026-11-19T05:30 | 2.2748 | 2.4582 | -0.1834 | 11.6899 / 13.7417 |

In the continuing evening dispatch, both planners exported 13.350 kWh before 23:30. Search entered static off-peak with 20.086 kWh and legacy with 18.835 kWh. When the EV finished early, search exported 21.546 kWh before 23:30 and entered with 1.000 kWh. Legacy exported 18.869 kWh and entered with 2.473 kWh. These scenarios isolate when search actually creates more evening discharge opportunity.

The benchmark prints per-planner elapsed time across every replan, plus edge counts, explored graph states and peak traced Python memory for each opening search. Run it from the repository root with `PYTHONPATH=deployment/files:deployment deployment/.venv/bin/python -m pytest -qs deployment/tests/test_planner_backtests.py`.

### Continuous recorder replays

Starting 30 October at 05:30 UTC, each planner carries its own simulated house battery and control state through the entire run. Both can see past the scoring deadline. This removes the incentive to empty the battery solely because the benchmark ends. The search still assigns zero value to inventory at the end of each rolling forecast.

**Diagnosis of the original seven-day loss.** Eleven half-hours inside the guaranteed static period carried hourly recorder means of 20.97–21.92p/kWh. Each copied hour straddled a 05:30 or 23:30 tariff change. The corresponding hourly recorder extrema were 6.6p and 36.294p. The replay now uses the known 6.6p inside the static window for hourly-source rows and retains the recorded estimates elsewhere. Exact dynamic half-hour prices outside that window remain uncertain.

| Seven days, 12-hour lookahead | Legacy cost (£) | Search cost (£) |
| --- | ---: | ---: |
| Original forecasts and scoring | 5.1185 | 5.3854 |
| Original decisions, corrected electricity bill | 5.0258 | 5.2776 |
| Both planners replan with corrected prices, original search | 4.7038 | 4.5569 |

Billing alone accounted for 1.51p of the change in relative cost. Replanning accounted for another 39.87p. On the corrected tariff the original search won the 12-hour case but lost the 18-hour case by 24.01p. The latter was also a real search-quality issue. At the 18-hour opening, changing the first half-hour from unforced to 5 kW discharge with a 5.466112 kWh floor improved the same forecast schedule's net cost from −£0.423873 to −£0.429618. All subsequent commands were identical. The new local search tests such changes directly.

| Replay with corrected static rates | Legacy operating cost (£) | Previous search (£) | Revised search (£) | Revised saving (£) |
| --- | ---: | ---: | ---: | ---: |
| 7 days, 12 h | 4.7038 | 4.5569 | 4.6890 | 0.0148 |
| 7 days, 18 h | 4.7309 | 4.9710 | 4.6481 | 0.0827 |
| 13 days, 12 h | 13.7681 | 12.7711 | 12.7569 | 1.0112 |

Changing the first actions can worsen realised rolling cost even when the revised candidate costs less on its own forecast. In the 12-hour week the revised search spent 13.21p more than the previous search and finished with 1.33 kWh more. Closing energy is reported separately from the score. The two seven-day runs use the first week of the thirteen-day period.

The benchmark independently evaluates both implementations on the same physical observations and forecast. Legacy owns its cycle continuation. Search constructs its own candidates from the current request. The audit reports when a feasible legacy schedule is cheaper and checks any certified search lower bound against that independently replayed schedule. Historical figures in this document predate removal of the legacy candidate.

### EV forecast sensitivity

The simulator takes an `EVChargeLimit`. `BATTERY_CAPACITY` consumes the available opportunities until the supplied EV stored energy reaches its configured capacity. `UNLIMITED` draws through every supplied opportunity, including when SOC is unknown or full. Equipment capacity and the connection status are independent of this limit. The simulator supplies the expected charging intervals used to construct tariff forecasts.

The paired tests use the first seven days of the 30 October recorder fixture for PV and the same site demand profile. EV visits, tariffs and dispatch opportunities are synthetic. Each evening announces 17:00–20:00 and 21:00–23:30 dispatch. A half-hour with actual EV draw receives the 6.6p import rate through settlement end. Unqualified dynamic slots cost 36.294p. The 23:30–05:30 static period always costs 6.6p. Only the announced evening dispatches operate the EV charger. Both planners see current qualification and charger-stop events. They receive rolling 12-hour forecasts across the benchmark deadline.

A 63 kWh EV uses a 7.4 kW charger at an assumed 95% efficiency. Each visit starts at its specified arrival SOC and disconnects at 05:30. This represents daytime driving between visits. The simulated home battery carries across the week. Only physical EV demand and realised tariffs contribute to scoring. Both planners control the home battery, with EV charging following the dispatch. No live NissanConnect input is required to reproduce these cases.

Run `PYTHONPATH=deployment/files:deployment deployment/.venv/bin/python -m pytest -qs deployment/tests/test_ev_forecast_backtests.py` for the weekly operating cost, closing energy, terminal shortfall, qualified half-hours and metered EV energy of all sixteen runs.

| Arrival | Qualified half-hours per night | Legacy operating cost (£) | Search, unlimited EV (£) | Search, observed SOC (£) |
| --- | ---: | ---: | ---: | ---: |
| 17:00, 75% | 5 | 1.1616 | 1.1115 | 1.1005 |
| 17:00, 50% | 9 | 7.9815 | 7.8275 | 7.8275 |
| 17:00, 95% | 1 | -2.9008 | -3.1065 | -3.1210 |
| 21:00, 75% | 5 | 2.3644 | 2.2130 | 2.2130 |
