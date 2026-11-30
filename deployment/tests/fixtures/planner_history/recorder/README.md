# Recorder data for battery planner comparisons

## Fixed tests and benchmarks

The tracked `fixed.json.gz` is the offline input for the five fixed windows and recorder unit tests. It contains normalized settlement rows, as-of rate and forecast updates, dispatch intervals, permissions, prior-day PV, and selected independent meter samples for the metering assertions. Account identifiers, original HA metadata, recorder IDs and unrelated entities are excluded. Cumulative charger readings are rebased, preserving differences. UTC timestamps are retained because tariff and dispatch boundaries are part of the test.

## On-demand fuzz source

The compressed JSON Lines file is an offline extract of the battery-control entities from a single SQLite read transaction. Run the accompanying SQL with the SQLite CLI against a read-only Home Assistant recorder. It preserves recorder state and attribute revisions, unavailable and unknown states, and meter statistics. It includes inverter configuration and observed power for validation. Using historical home-battery commands or realised grid flows as the counterfactual dispatch would bias a planner comparison.

Each line is an array. Unix timestamps are UTC seconds. Entity and metric IDs belong to this snapshot. Join attributes by ID, never by nearest timestamp.

| Record | Fields after record type |
| --- | --- |
| bounds | Earliest and latest retained state-update timestamps across the recorder |
| entity | Recorder metadata ID, entity ID |
| attributes | Attributes ID, JSON object |
| state | State ID, entity metadata ID, update timestamp, change timestamp, report timestamp, state string, attributes ID |
| metric | Statistics metadata ID, statistic ID, unit, source |
| 5min / hour | Metric ID, bin start, mean, minimum, maximum, state, sum, mean weight, reset timestamp |
| complete | Source count of selected state revisions and distinct referenced attribute IDs |

State history is change-driven. Order events by update time and state ID. A sparse stream can represent a stable value. An explicit outage, unknown initial state, or missing meter coverage requires separate handling. At a decision time use the latest snapshot published by then. Preserve future intervals inside that snapshot, including revisions that cancel a previously announced slot. Inspect forecast attributes before using an entity as evidence of an interval-level forecast.

## Fixed tests to derive

- Replay a discontinuous dispatch evening. At every publication retain the predicted intervals from that version. Check actual EV consumption, settlement permission, battery charge during each opportunity, export during each gap, and house energy at 23:30.
- Replay an early charger stop strictly inside the last published dispatch. Require sustained standby, credible continued connection and no known withdrawal or interruption before labelling it a possible full anchor. A later resumption without unplugging weakens the inference. Integrate measured AC energy backwards only within a continuous connection, with the assumed capacity and efficiency stated. Keep the inference separate from measured SOC.
- Add controls for an ordinary end-of-slot stop, unplugging, a withdrawn or shortened dispatch, missing plug evidence and a charger dropout. A zero reading alone should not produce a full anchor.
- Revisit the low house SOC on 19 November. Verify setup from the last available inverter sample, consistent energy across replans and a full lookahead beyond the scoring cutoff.
- On complete meter intervals, check integrated EV power against the cumulative charger meter, detect resets and check the site-power balance with consistent signs. Flag intervals that need a load proxy.

## Random-window comparison design

Run this separately from deterministic regression tests. Choose a fresh random seed by default, accept a supplied seed for reproduction, and write the seed, snapshot checksum, planner versions/settings and **actual windows** to the report.

1. Precompute eligible contiguous coverage for the required inputs, carrying forward known pre-start states and the latest published dispatch and tariffs. Include a full unscored forecast tail at every scored cutoff. Treat gaps in high-frequency meters and missing forecast vintages explicitly. Label any hindsight proxy. For the observed-SOC arm require either genuine telemetry or a separately labelled, credible inferred session.
2. Sample a duration first, then sample a start uniformly among eligible starts for that duration. Initially use half-hour boundaries and duration bands of 6–24, 24–48 and 48–72 hours, with equal band weights and uniform half-hour durations within each band. This distribution measures performance across horizons; report band results separately. Add a separately labelled evening panel stratified by the number of disjoint dynamic opportunities.
3. Give every scheme exactly the same windows, initial house SOC, known installed configuration, physical EV trace, tariff settlement and forecast publication sequence. Carry each strategy's own state after initialisation. For a cold-start comparison define the same prior-history rule for all planners. Replan on the same external events plus each scheme's own control boundaries. A model using retrospectively inferred SOC is an oracle arm; ordinary planners can only see facts as they arrive.
4. Collect paired operating costs, paired differences, pence per day, opening and closing house energy, dynamic-slot count, pre-static charge/export and exclusions. Retain outliers and their first divergent actions. An economic loss is a result. Assertions apply to feasibility, common inputs, complete lookahead and scoring integrity.
5. Random windows from these few days overlap. Report distinct dates and sessions, and keep scenario-weighted averages separate from time-weighted operating cost. Reserve whole future days for out-of-sample evaluation. Promote a sampled window to a named regression only after identifying a reproducible mechanism.

## November 2026 capture

`2026-11-21.jsonl.gz` spans 11 November 04:12:00 through 21 November 20:29:18 UTC. It contains 774,801 state revisions for 286 entities, 435,337 referenced attribute objects, 285,508 five-minute statistics and 23,780 hourly statistics. The SHA-256 of the compressed archive is `d247c1c1e1857d299f1570655d6c069d05028735162e3a3130c4d30fe702f9c7`. All entity, attribute and statistics references were verified against the archive and state and attribute counts matched the source trailer.

Use 12 November for two evening dispatches, 13 November for three separated pre-static dispatches and repeated charger stops, and 15 November for two short late-evening dispatches. The dispatch sensor records actual transitions separately from revisions to planned intervals. Across this snapshot the Octopus EV SOC was always unknown and the plug sensor always unavailable. Treat reconstructed SOC as an inference with explicit assumptions.

## Running the comparisons

From the repository root, run the fixed tests with `PYTHONPATH=deployment/files deployment/.venv/bin/python -m pytest -q deployment/tests/test_recorder*.py`. To run all three planners on five fixed windows, six fresh random windows and the evening panel:

```sh
PYTHONPATH=deployment/files deployment/.venv/bin/python deployment/tests/recorder_comparison.py \
  --workers 4 --random-count 6 --evenings --report /tmp/planner-comparison.json
```

Random and evening-window runs fetch the currently retained recorder history over read-only SSH into a private temporary directory and remove the export after loading. Fixed-only runs use the Git fixture without SSH. For a reproducible fuzz draw supply both `--seed` and `--snapshot /private/path/to/export.jsonl.gz`; a seed alone reproduces a draw only while coverage is identical. The report records the digest of each input. The ordinary random sample balances duration bands in groups of three. The optional evening panel samples one noon-to-noon window for each observed count of separate discounted periods between noon and 23:30. This groups by the fused price used for settlement. Dispatch on/off transitions have their own fixed tests.

Dispatch, authorisation, price and solar forecast updates and half-hour boundaries trigger replanning. Paired comparisons execute scheduled controls between common external events. The replay harness also supports a schedule-dependent cadence for separate experiments. Each run cold-starts unforced from recorded house energy. Site demand uses the existing non-EV profile. For PV, use the latest published forecast for the target hour when available, split evenly over both halves. Otherwise use the previous day's measured half-hour or zero if missing. Settlement uses the recorded solar meter. Actual EV demand is common metered energy averaged over each half-hour. Four bins on 13 November bridge a charger-power outage by interpolation of the cumulative meter. Import/export prices for settlement use the midpoint fused rate. An intra-half-hour decision currently receives simulated house energy derived from the whole half-hour’s mean demand and generation. A later charger start can therefore affect the simulated state before the recorded start. Treat these costs as sensitivity results until the physical replay follows meter events in timestamp order.

The finite search scenario (`assumed_ev_soc`) assumes 75% SOC for a 63 kWh EV per noon-to-noon visit, adds metered charging from completed bins at 95% efficiency and caps stored energy at capacity. The infinite scenario expects demand across all announced opportunities. Legacy also receives the all-opportunities EV forecast. SOC and plug state were unavailable throughout the snapshot. The report includes operating cost (lower is better), its import/export/wear components, closing energy and pre-static charge/export.

Each search window records the number of decisions with a zero optimality gap, the number without a proved lower bound, and the largest available gap in GBP. Subtract the first two counts from total decisions to obtain the number of positive gaps. Operating costs use the schedule returned by each search, including decisions whose optimum remains unproved.

### Continuous paired evaluation

The fixed continuous replay starts at 16:00 UTC on 12 November and scores through 08:00 UTC on 21 November with twelve hours of forecast coverage reserved at the end. Each policy starts with the same measured battery energy, installs its own commands and carries its own state through all 416 half-hours. Both EV assumptions can be applied independently to each planner. Positive paired savings mean lower realised operating cost. Rolling windows subtract cumulative values at both endpoints and retain both inventory differences. Overlapping windows describe sensitivity to endpoints.

The two continuous fixtures contain normalised numeric measurements, dates, prices, charging windows and forecast publications. The site fixture stores charger power changes in watts and five-minute mean PV watts. For the 77-minute charger outage on 13 November the bracketing cumulative meter increment is 0.00040 kWh, spread over the outage. The 1.2-second and 14.1-second dropouts on 15 and 18 November retain the last observed charger power. Assigning a whole cumulative-meter update to one of these short gaps would produce an impossible 324 kW spike. Household consumption uses the standard demand profile. Settlement uses the recorded midpoint tariff per half-hour. The forecast uses only information available at decision time. Recorded permissions and tariff events are shared inputs. Finite EV energy is inferred under the 75% arrival assumption.

To reproduce the paired finite-EV heuristic comparison from the repository root:

```sh
export PYTHONPATH=deployment/files
for policy in legacy heuristic; do
  deployment/.venv/bin/python deployment/tests/continuous_evaluation.py "$policy" assumed_ev_soc \
    2026-11-12T16:00+00:00 2026-11-21T08:00+00:00 > "/tmp/$policy.csv"
done
deployment/.venv/bin/python deployment/tests/continuous_scores.py /tmp/legacy.csv /tmp/heuristic.csv
```

Use `search` for 0.321536 kWh energy buckets and `infinite_ev` for unlimited EV demand. The heuristic returns its best feasible schedule even with an outstanding optimality gap. All three follow their public planning entry point.

## Coverage audited on 30 November 2026

The private captures dated 21 and 30 November overlap. The first loads 472 contiguous half-hours from 12 November 00:00 UTC through 21 November 20:00 (exclusive). The second loads 470 from 21 November 00:00 through 30 November 19:00. Together they cover 18 distinct complete UTC scoring days, 12–29 November inclusive, each with a further 12 hours of inputs. Do not count the overlap twice. These are input-coverage checks. The common-clock replay uses modelled non-EV household demand and midpoint settlement rates. The new capture includes the renamed roof PV meter's five-minute means. Both raw captures are private fuzz inputs.

Earlier hourly extracts contain PV and charger watts, import and export rates, and inverter SOC where available. Using numeric hourly means, 84 complete UTC days contain both power series and both prices between 5 September and 29 November. Requiring SOC in every hour leaves 82. Allowing the separately stored hourly tariff state when a mean is missing expands coverage to 222 complete days between 28 February and 29 November, including 96 with SOC in every hour. These are counts before requiring an unscored lookahead. Hourly tariff states do not establish when dynamic permission was published or validated. Keep these sensitivity replays separate from the November permission-aware comparisons.

On the tracked 30 October 05:30 to 12 November 05:30 hindsight replay, the ordinary RelaxationPlanner at bc433f5 cost 1302.922p, and the confirmed-refill draft cost 1318.285p. Both finished at 32.1536 kWh. This fixture estimates dynamic permission from charger activity and price. It can measure the cost of conservative operation when future conditions are supplied with hindsight, but cannot establish how the policy responded to a real dispatch cancellation.

## Four-policy comparison

Run `PYTHONPATH=tests:files:. .venv/bin/python tests/export_policy_comparison.py` from deployment. Each JSON output row contains the panel start, EV assumption, two policy switches, decision count, cumulative daily cost in pence and closing kWh. The three bill components are in GBP. Each arm uses the same candidates and public planning entry point. Control selection and stored energy evolve independently on the shared decision clock.

The sanitised policy-12 and policy-21 fixtures score two consecutive nine-day panels beginning at midnight UTC on 12 and 21 November, respectively. Each cold-starts from its observed opening energy. The later panel follows each arm through 07:00 on 30 November to compare overnight inventories. Both fixtures provide a further 12 hours of forecast history. They include timestamped forecast, dispatch and permission revisions, numeric prices, five-minute mean roof PV and charger watts, and modelled household load. The four half-hours with missing five-minute charger data in the first panel and one in the second use the half-hour cumulative meter estimate distributed evenly over that bin. Settlement uses the half-hour midpoint prices. Five-minute means do not resolve changes within a five-minute bin. Hourly household load and the 75% arrival SOC in the finite-EV arm are model inputs.

The baseline runs the live planner directly. The three experimental arms run only in the offline test package. Timing compares only the cheapest witnesses already considered, with identical ending battery energy. At every simulated flow boundary the candidate must have exported at least as much battery energy cumulatively, strictly more somewhere and exactly the same total by the end. Battery export counts only metered export attributable to battery discharge. The reserve switch independently restricts refill credit for a forced export to the energy actually simulated during confirmed permission. Ordinary cost planning still models provisional dispatch.
