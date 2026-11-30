# Discharge timing under uncertain dispatch

## What the relaxation solves

For each forecast segment the planner builds a lower convex envelope relating the change in stored energy to operating cost. The envelope allows a segment to spend fractions of its time in different power modes. For example, the relaxed solution can ask for half a segment's maximum discharge energy. A forward pass computes the minimum ideal cost for each reachable ending energy. A backward pass recovers one ideal trajectory. Reconstruction turns the trajectory into installable commands. The physical simulator applies targets, reserve protection and permissions and prices the grid flows. The planner compares these replayed candidates and local refinements. The ideal trajectory alone certifies neither the reconstructed schedule nor what it will cost after a forecast revision.

An earlier-discharge opening can generate another candidate. The simulator computes its ending state and the relaxation solves the continuation. Choosing between replayed schedules by surplus kWh-hours changes the ranking on cost ties. Allowing a premium changes the primary objective. Both options also introduced the extra candidate, so a comparison with the current planner must isolate candidate generation from ranking.

## Isolating the original effect

With candidate generation alone, the high-SOC surprise case again saved 5.02p. Enabling the candidate only before the announcement saved 0.00p. Both policies entered that slot with 24.0024 kWh. Enabling the candidate only on the first decision after publication saved 6.41p. Requiring a genuine increase in projected peak-period export produced the current planner's cost in all five synthetic cases, all five updated recorder evenings and the 208-hour replay (within 0.001p).

The direct intervention starts at 13:00 with 13:30–16:00 and 19:00–21:30 opportunities published. It holds the battery unforced or installs a reserve-protected discharge until 13:30. All runs then use the same current planner on their own state. At 13:30 the published slots persist, the intervening three hours become cheap too, or both slots are withdrawn. These are hypothetical inputs with modelled load, zero PV and unlimited EV demand. Every trajectory ended full at 05:30. Positive differences below are **pence saved by the early discharge**.

| Opening SOC | Published slots persist | Slots joined by three extra cheap hours | Both withdrawn |
|---|---:|---:|---:|
| 26% | 0.21 | 10.26 | −53.77 |
| 53% | 4.78 | 7.53 | 0.00 |
| 92% | 8.23 | 14.81 | 0.00 |

At 53%, an early discharge bought an extra 0.563 kWh of dynamic charging in the extended case. The current planner already selected discharge in this reconstruction. At 26%, withdrawal led to an extra 2.213 kWh of peak import. A reserve computed using forecast recharge can legitimately fall when that recharge is expected. Its surplus has a different value if the slot is subsequently withdrawn.

## Replay comparisons

The five later evenings use a common decision clock at half-hours and changes in five-minute sampled permission, current tariff, charger draw or dispatch publication. At each decision the request uses the last recorded guard expiry and tariff at or before that instant; the EV forecast uses the latest observed draw threshold in the current bin and the published mask later. Settlement uses separate five-minute charger and PV means, midpoint prices and recorded permission. Modelled house load is 500 W. The recorder also showed 1.9–3.1 W charger draw, 53% battery SOC and no active charging permission at the 15-minute samples from 13:05 to 14:05 on 30 November. That partial observation motivated the sensitivity case. It does not reconstruct that day's PV or load forecast.

The later cases use a 24-hour lookahead and the earlier 12–21 November continuous fixture uses its usual 12-hour lookahead. Compare each policy within its column. The 25 November evening was held out of the development panel. All five later endpoints were full to within 0.001 kWh. The continuous endpoints were equal at 21.494 kWh. No terminal energy credit was applied.

| Policy | Five later evenings, p | Earlier 208 hours, p |
|---|---:|---:|
| Current | 1804.68 | 786.14 |
| Try a discharge opening in peak periods; rank on forecast cost | 1800.57 | 786.14 |
| Same, require an increase in first-interval physical grid export | 1804.68 | 786.14 |
| Give early end of the remaining dynamic run 5% weight | 1807.05 | 812.38 |

The peak-only saving of 4.11p occurred on 29 November and vanished when the candidate had to export more in the first interval. Changing a continuation can change actions before the next actual replan. The five later evenings had 251 planning decisions; the continuous replay had 1,030. On the continuous run the 5% policy spent 43.46p less on imports and 5.34p less on wear but received 75.03p less export revenue. That loss persisted at equal inventory. The local 5% replay took 0.60 s p95 and 0.93 s maximum per decision there, versus 0.10 s and 0.16 s for the current planner. These are workstation measurements.

Two changes confined to the deterministic solver also failed to generalise. On the first 72 hours of the continuous fixture the current planner cost 44.39p. Adding a reconstruction that preferred lower predecessor energy at equal ideal marginal cost cost 62.95p. Trying all available opening modes with reoptimised continuations cost 70.76p. All ended at 7.520 kWh. Offering an extra candidate can improve a frozen-request cost and still worsen the rolling policy.

## Forecast design

The forecasting layer should describe plausible future EV draw, tariff and charge permission jointly, preserving their separate meanings. Keep confirmed intervals identical in every alternative. For the decision before a provisional slot, compare the published opportunity, a shortened or withdrawn opportunity, and an extended or newly announced opportunity. Preserve the same first command in each world through the next information event, then solve a new continuation from that world's resulting state. Physically replay and price the commands. With calibrated probabilities, minimise expected operating cost, including wear. With uncalibrated probabilities, report the cost difference by outcome and the probability at which the decision changes. Avoid paying a fixed per-decision premium for battery headroom.

Current confirmation predicts future qualification. At quarter past each settlement half-hour, among announced next non-static slots, next-midpoint permission was present in 38/47 observations with current permission and 4/25 without it in the older fixture. In the five later evenings the figures were 24/28 and 0/7. These are correlated half-hours across relatively few sessions. They estimate next-slot qualification, not arrival of an unannounced long session or the probability that the entire remaining schedule disappears. A prototype applied the older rates only to losing the next announced half hour. It cost 1811.93p across the five later evenings versus 1804.68p for the current planner. A predictive signal alone does not establish a beneficial dispatch policy.

Keep the current live policy. Use held-out EV connections, early stops, complete withdrawals and extensions to validate the joint duration forecast before choosing weights. Grade cash and ending inventory under repeated replanning. Preserve direct first-action interventions to establish whether improvements actually came from making room before publication. A future implementation can share the relaxation's cost curves across candidate continuations, but must carry full simulation state and confirmed qualification across the decision boundary. The experiments here exercise unlimited EV demand only.

## Reproduction

From `deployment/`, set `PYTHONPATH=files:tests` and use the deployment virtual environment:

- `python tests/headroom_intervention.py` runs the prospective 13:00 intervention.
- `python tests/headroom_observations.py` runs the five observed-clock evening comparisons.
- `python tests/headroom_continuous.py` runs the 72-hour comparison; add `--full-history` for the continuous 208-hour comparison.
- `python tests/headroom_design.py` reproduces candidate comparisons on the original half-hour panel; add `--holdout` for the 25 November coarse-clock case.

The two new fixtures contain normalized readings and relative intervals only. The 26 November evening was omitted because a five-minute charger measurement was missing. The recent replay represents forecast publications and observations at five-minute resolution. A revision between samples is first visible at the next sample. Future dynamic windows beyond the published fixture are absent. The independent continuous replay uses its separate event-clock and physical-settlement implementation.
