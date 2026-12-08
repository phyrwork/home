# House battery control: native TOU schedules

This is the current runtime contract, superseding historical mode switching and
peak-shaving handovers described in the commissioning log and task cards.
The [11 September load-following test](solis-load-following-investigation-2026-09-11.md)
proved that this inverter supplies changing house demand in Feed-In Priority
with actual Grid Peak Shaving off and no active TOU slots. A short
[25 September calibration test](house-battery-commissioning-log.md#25-september-2026-export-calibration--30-w-to-0-w)
reduced mean settled utility import from about 53 W to 31 W after Battery Saving
had been disabled; later readings reached 12–18 W import. Longer observation
remains pending; the earlier export transient was not re-tested.

## Site power tree

The connections below follow the physical installation described on 29 November 2026.
CU means consumer unit. Solid lines show electrical connections. Power can flow in
either direction on the grid, house and battery connections.

![Site power tree showing meter positions and the separate load-following signal to the garage inverter.](equipment/site-power-tree.svg)

| Measurement point | Home Assistant power entity or evidence |
| --- | --- |
| Grid connection, including EV | Octopus electricity current demand. Positive is import, negative is export. |
| EV charger branch | `sensor.ev_charger_energy_meter_power` measures charger demand. |
| House branch, downstream of the EV split | The garage inverter uses this meter for load following. A commissioning register read returned phase A and total meter power, with negative indicating import in that sample. HA exposes the cloud meter total as `sensor.garage_inverter_telemetry_garage_inverter_power_grid_total_power` (SolisCloud `psum`). Negate it for import-positive house-branch power. [Commissioning readback](solis-load-following-investigation-2026-09-11.md) |
| Roof inverter AC connection | `sensor.solar_generation_meter_power` derives power from pulses counted on the standalone PV energy meter. At low generation the time between pulses increases. |
| Garage inverter battery connection | `sensor.garage_inverter_telemetry_garage_inverter_battery_power` reports battery-side power. The inverter also consumes energy in conversion. [Energy source audit](energy-source-audit-2026-09-20.md) |

For readings aligned in time and expressed with import positive, **house-branch
net import = Octopus grid demand − EV charger demand**. The house meter already
excludes the EV. Its reading still includes the effects of roof generation and
battery charging or discharging. For example, the house can draw zero at this
meter while the battery supplies the lights. Delayed inverter telemetry and
pulse-derived PV readings make instantaneous comparisons unreliable around load
changes. When checking the house-meter mapping, compare readings over the same
time interval and account for their sign conventions.

### House power sensor plan

On 29 November 2026, a 24-hour Recorder check found that total and phase 1
meter power agreed on all 230 paired numeric updates. Against Octopus demand
minus EV power, the negated total had a median absolute difference of 53 W
across 223 comparisons, including 25 with the EV drawing over 1 kW (222 W
median difference). The comparison used the nearest Octopus update within
60 seconds of the inverter timestamp and the last recorded EV value.

The median SolisCloud timestamp spacing was 300 seconds. Across 271 numeric
timestamp records, median arrival age was 3.5 seconds and the 95th percentile
was 94 seconds. Immediately before the next timestamp arrived, age was typically
303 seconds (95th percentile 606 seconds). This measures age relative to the
cloud timestamp. Physical meter sampling can precede that timestamp.

1. Use the cloud meter as the baseline for signed **house-branch net power**.
   The deployed integrations use SolisCloud. The control integration exposes
   cloud AT read endpoints. Commissioning obtained FC04 meter words 33263–33264,
   but the captured frames alone do not establish a local transport or a polling
   rate that can coexist with V2. Use recorded data first.
2. For **household consumption excluding EV**, align roof PV generation,
   house-branch net import and the garage inverter's AC exchange. Add roof PV
   and inverter AC delivery to net import, counting AC charging as negative
   delivery. Verify that the AC channel captures charging as well as discharge.
   In the 24 hours checked on 29 November, every numeric Recorder state for
   AC Output Total Power was zero while battery power ranged from −4.94 to
   +5.05 kW. The cloud Total Consumption Power channel also fell below 1 W
   in 162 of 163 five-minute bins over seven days with roof PV above 500 W
   and absolute battery power below 100 W. Neither series is validated as
   a household demand target. Evaluate interval energy from the signed branch
   meter, independent roof PV meter and loss-adjusted battery energy, with
   idle inverter consumption assigned explicitly.
3. Compare integrated energy across daylight, overnight charging, export and EV
   sessions. Use aligned interval totals for the usage model. A faster branch
   reading alone cannot correct stale inverter AC samples or sparse PV pulses.

## Fixed commissioning and ownership

The S5-EH1P6K-L is commissioned in Feed-In Priority, with Allow Grid Charging on,
Battery Reserve enabled at 10%, EMS disabled, and actual Grid Peak Shaving off.
As of 25 September, Battery Saving is disabled (user reported) and Export
Calibration is 0 W (HA confirmed with an observed physical import reduction).
These are manual settings: the controller does not check or enforce them, and
authoritative device readback and longer validation remain pending.
Runtime writes are restricted to TOU time/current/target/enable entities in the
legacy `solis_cloud_control` integration. The controller checks its readable
commissioning prerequisites before new operations; it does not repair them.

A separate automation synchronises the inverter clock with Home Assistant at
23:15 Europe/London each day, before the standard overnight charging window,
then requests a refreshed clock reading. This maintenance write prevents clock
drift accumulating past the controller's one-minute safety limit; it does not
change that limit or write TOU schedules. Solis API failures can still prevent
a sync. A notification-only automation checks controller health every minute
and raises one persistent notification after an hour of continuous degradation,
including the last error. It uses the controller's `degraded_since` timestamp
so automation reloads do not reset the threshold, and dismisses the notice when
health returns to healthy. These automations live in `automations/house_battery.yaml`.

The legacy peak-shaving entity represents storage-mode register 43110 bit 11.
The working Grid Peak Shaving control on this inverter is 43483 bit 7 (CID
9023). Verify the latter independently during commissioning. It has no runtime
entity mapping in this controller.

The controller has exclusive schedule ownership: it observes all twelve
charge/discharge directions, stops conflicting active directions, and uses the
configured allocations for its three purposes. Do not run another schedule
writer concurrently. `solis_tou` is not installed or deployed.

## Economic plan

The live planner caps simulated AC charging at 4.5 kW and discharging at
3.9 kW, or the observed inverter capability if lower. From 30 November to
8 December 2026, fresh Solis samples at 20–90% SOC with a running 100 A slot
showed two distinct DC power steps. Charging medians were 4.50 and 5.03 kW
(309 and 222 samples). Discharging medians were 4.28 and 4.93 kW (221 and 201
samples). The lower step clustered near 82.7 A in both directions. The cause
of the step changes is unconfirmed.

With the configured 95% efficiencies, the planning caps correspond to
4.28 kW into the battery and 4.11 kW out of it. The lower step leaves a
charging allowance for variability. The inverter still uses the available
native slot current. The household reserve taper uses the inverter's upper
discharge capability so it accounts for how quickly the reserve can be drawn
down before static off-peak starts.

- The 10% global reserve is fixed. Forecast house requirements and the 2 kWh
  configured margin are additional reserve protected from **forced export**.
- The forecast horizon is the next standard cheap refill, not a speculative
  bonus dispatch. Forecast PV offsets concurrent load but is not banked as
  future stored energy. Dynamic discharge targets round upward to common
  supported slot increments, with a 2% SOC stopping margin. The same margin prevents rearming export
  at the stopping boundary; the native slot target itself is unchanged.
- Cheap import opportunities charge toward 100%. Prices and profitability are
  separate from household charging permission. All charge/recharge intervals
  must fit within guaranteed 23:30–05:30 Europe/London off-peak or the currently
  qualified half-hour. A bonus period qualifies when smart-control state and EV
  power above 50 W overlap with fresh evidence from that same period. Power uses
  HA `last_reported` (maximum age two minutes); smart state uses the successful
  Octopus dispatch retrieval timestamp (maximum age five minutes). Both must be
  observed after controller startup. Charge Cap is assumed enabled.
- Qualification survives the EV stopping, Boost starting or a subsequent source
  failure until the half-hour ends. The next period requires new evidence.
  Source changes and minute/boundary wakeups reevaluate the guard; no historical
  latch is restored. Ordinary leases retain their shorter 15-minute/component
  limits. Cycle recharge is gated independently of discharge. The controller
  stops unauthorized native charge slots even when planning/telemetry is
  unavailable and rechecks permission before enabling prepared schedules.
  See [billing rules and evidence](intelligent-octopus-battery-charge-guard.md).
- Action priority is eligible authorized charging, then export of surplus above
  the control reserve, then idle. A cheap period never blocks surplus export.
  Permission changes can preempt ordinary export or charging; direction changes
  still require a confirmed stop. Full-SOC cycling remains enabled in cheap
  periods, using the existing duration helper and adjacent discharge/recharge
  schedule. Recharge is armed before discharge; the inverter clock performs
  their handover. Midnight splitting retains the commissioned 23:59 boundary
  and its explicit one-minute gap.
- `IDLE` means no forced slot is needed; the inverter follows house demand.
  There is no `RESERVE_FOLLOW` action or mode-changing fallback.

## Reconciliation and failures

One serialized worker compares the desired schedule with HA observations.
It prepares disabled slots, enables recharge before discharge, and leaves
unchanged settings alone. Disabled slots are not reset just for housekeeping.
Starts retry at 0/15/60 seconds for an unchanged generation, then at one-minute
intervals while still authorized. Stops take precedence, retry with capped
backoff, and never select a different operating mode.

Communication health is separate from economic intent. Last good telemetry
and capabilities can support tariff/forecast planning through read gaps.
Cached observations are never sent to the writer. Missing controls prevent
new slot preparation or confirmation. Fresh telemetry uses the existing
30-minute maximum device-sample age and one-minute future-skew tolerance;
a successful HA lookup does not renew the device timestamp.

Without fresh SOC, no new discharge is authorized. A confirmed cycle pair can
finish on the native clock, retaining its armed recharge; further discharge
legs wait for fresh SOC. Known expiry and withdrawn tariff authority still
require cleanup. Fresh SOC below the safety floor stops forced discharge;
cheap charging is allowed to recover a low battery.

A successful service plus matching HA state is HA-level confirmation, not
independent physical readback. Following a timeout/error, the adapter records
the post-failure state and blocks dependent changes until a later report.
It requests a coalesced entity refresh, at most once per minute when necessary.
Optimistic state emitted by the failing service cannot itself clear this block.

Diagnostics retain their entity IDs and last known values. Attributes expose
`telemetry_timestamp`, `telemetry_age_seconds`, `telemetry_stale`, and
`schedule_confirmed_at`; the heartbeat also exposes `last_controls_read_at`.
Action describes the desired schedule, while health/error/pending-operation
attributes describe whether application is complete. No `fail_safe` mode exists.

## Startup, shutdown, and deployment

Startup reconciles observed slots against the current plan before enabling
new ones. Shutdown has a 30-second total budget, including the running worker
and slot cleanup. It reports incomplete cleanup and does not change mode.
The existing heartbeat sentinel issues one HA persistent notification identity
for a stale heartbeat and dismisses it on recovery. Its ten-minute startup
grace, three-minute stale threshold and one-minute checks are retained; it
never writes inverter settings.

Native TOU times repeat daily. An end time is not permanent expiry: an outage
can leave a slot armed to recur tomorrow. Pending stops and shutdown failure
must remain visible, with reconciliation on recovery. There is no claim of
physical stop confirmation when the API cannot provide one.

For rollout, keep the controller/watchdog disabled until legacy entities and
commissioned settings are checked. Install the component and YAML together,
check HA configuration, and enable the include only when ready. Run the full
Ansible deployment after targeted iteration. Validate actual charging/export
and a full cycle when SOC and the tariff window permit. For rollback, disable
the controller and perform bounded slot cleanup without changing mode or peak.

## Preserved experiment

All tracked and untracked experimental Solis TOU work was saved in Git stash
`15c0b2f0ebb94436f72a661664a48410b4803b54`, named
`solis-tou-experiment-before-controller-simplification-20260911`.
It includes the complete component, deployment changes and investigation files.
Do not pop it into the simplified branch; use a separate branch when revisiting
it. Only the reviewed legacy telemetry 10-to-45-second timeout deployment patch
and the load-following evidence were carried into this implementation.

## Preliminary household-load calibration, 29 November 2026

The September commissioning capture provides an AC cross-check for the apparent
114 W discrepancy. In steady low-power discharge, a sample reported 160 W DC
and 42 W AC delivery, a 118 W difference. With forced charging it reported
5,607 W AC drawn and 5,014 W DC charging, a 593 W difference. These register
samples support a real AC/DC difference at both operating points. They do not
identify how much is fixed standby consumption. [Commissioning capture](solis-protocol-fixtures/load-following-events-2026-09-11.jsonl)

An exploratory November model uses house-branch net import plus roof generation
plus DC discharge minus DC charge, less an empirical correction in watts:
96.5 + 0.0607 × DC discharge + 0.0933 × DC charge, with both directions entered
as positive magnitudes. This estimates non-EV load downstream of the inverter
loss allocation. Keep the same losses out of the household profile if modelling
them separately on the battery path.

The fit used the first two thirds of the available five-minute data and three
operating bands: 100–500 W discharge, over 4 kW discharge and over 4 kW charge.
Each retained bin and its neighbours had PV below 5 W and EV below 20 W, with
battery power spanning under 90 W and inverter-reported load spanning under
130 W. The centre bin required reported load above 5 W. The fit target was
inverter-reported load. In the later period beginning 26 November 07:15 UTC,
median signed errors were −2 W, +2 W and +6 W in those bands (105, 127 and
109 bins). Substituting Octopus minus EV for the inverter meter gave −5 W,
+47 W and +75 W respectively. Idle was less consistent, with only 20 held-out
bins and a +26 W median error. The fit has little coverage at intermediate
power and has not been validated against a separate household submeter.

As an initial forecast comparison, using the preceding 42 days' mean by local
clock hour and weekday/weekend reduced hourly mean absolute error from 249 to
188 W on 13 complete days in 1–14 November, and from 247 to 158 W on all 14
days in 15–28 November. The comparison used 2,347 common hourly observations
and the retrospectively calibrated load estimate. Of these, 41 estimates were
negative and retained for diagnosis. These figures are exploratory because
meter calibration used later November data and hourly means can hide direction
changes. They do not establish a safe reserve or an unbiased ground truth.

### Independent counter check and planner boundary

For a forecast used with the deployed planner's 95% conversion factors, estimate
effective non-EV demand from hourly **energy changes** in kWh:

    supplier import − supplier export − EV charger + roof generation
    + 0.95 × battery DC discharge − battery DC charge / 0.95

This balance leaves standby and any losses beyond the planner's assumed conversion
losses within effective demand. Subtracting a further fixed 114 W here would
remove demand that the deployed simulator must serve. A model for appliance-only
demand would use a different boundary. Accumulate signed residuals before applying
any nonnegative constraint to a forecast. The battery counters advance in whole
kWh and can give negative residuals in individual hours.

I compared finalized supplier import/export statistics, roof and EV pulse/meter
energy totals and directional battery energy counters with the earlier
power-derived reconstruction. Across 27 complete November days the two methods
differed by 2.07 kWh/day on average even using the same fitted conversion model.
Roof power integration alone exceeded the roof energy counter by 2.61 kWh/day.
Forty of 41 negative hourly power estimates occurred during PV generation,
all before November. At the root the mean absolute difference between supplier
net energy and hourly mean demand was 0.09 kWh at the recorded hour, versus over
2.2 kWh shifting by one hour either way. Use the generation counter and settled
supplier intervals as energy references.

A walk-forward comparison used the preceding 42 days of counter balances,
averaged by local hour and weekday/weekend, flooring only the resulting forecast
at zero. All forecasts used prior dates only. Against the effective-demand
counter balance, mean absolute daily error improved from 6.42 to 1.89 kWh on
13 complete days in 1–14 November, and from 5.98 to 1.20 kWh in 15–28 November.
For 05:30–23:30 using a half weight for each boundary hour, absolute error
improved from 5.73 to 1.80 and from 4.84 to 1.10 kWh respectively. The worst
underprediction was 8.12 kWh in the first fortnight and 1.13 kWh in the second.
These are retrospective household energy errors; PV forecast error and dispatch
uncertainty are separate. The calibrated clock-hour shape is less certain than
the daily totals: in the 29 November fit the 05:00 bin floored to zero for both
day types. Validate subdaily allocation before installing a rolling profile.

### Timing and meter disagreement

The largest counter-based forecast miss fell on 3 November. Between 20:00 and
22:00 UTC, settled grid import was 17.16 kWh and the EV counter advanced
8.69 kWh, leaving 8.47 kWh on the presumed house branch. Independent root and
EV power readings also showed about 8.26 kWh of net demand. The inverter's
house-branch meter reported zero average exchange in both hours, while the
battery reported average discharge of 455 and 392 W. The discrepancy is present
upstream of the fitted loss calculation. The data do not distinguish another
load outside the monitored house feed from a missing or incorrect branch
reading. Retain the day when scoring whole-site exposure, and flag it when
estimating ordinary house usage.

The 05:00 clock-hour anomaly also involves meter timing. Across complete
November days through the 28th (and any complete 29th excluded by coverage),
the mean root-minus-EV counter balance during 05:00–06:00 was −0.18 kWh;
the inverter branch power series implied +0.43 kWh. The corresponding battery
estimates differed by only 0.05 kWh. The cloud house-load sensor averaged
0.15 kW at that hour. A zero forecast is physically implausible here.

One offline candidate allocates each complete day's effective counter energy
over its hours in proportion to positive reconstructed demand using signed
inverter branch power, direction-adjusted battery power and roof pulse energy.
Train the same 42-day local-hour profiles from those allocations. It gives
0.57 kWh on average for the reconstructed November 05:00 hour. Its estimated
05:30–23:30 mean absolute forecast errors were 2.02 and 1.04 kWh for the two
November evaluation blocks, versus 5.73 and 4.84 kWh for the deployed profile.
Daily normalization can spread a single meter fault across all 24 hours;
the 3 November disagreement demonstrates the need to examine this separately.

### Recommended offline usage model

Use the [profile builder](../scratch/household_usage_profile.py) for cumulative
expected non-EV usage at V2's AC boundary. It uses complete 24-hour local days
from the 42-day window ending two days before the forecast date, allowing one
day for supplier reporting. Rebuild from settled inputs when available. Use
hourly deltas of Recorder statistics sums for the six counters in the balance
above. Use hourly mean branch and DC power only to allocate the day's energy
across hours. Average each local clock hour separately for weekdays and weekends.
The 29 November profile used 28 weekdays and 11 weekend days, giving 12.71 and
11.68 kWh/day respectively. Weekday and weekend estimates for 05:00–06:00 were
0.51 and 0.52 kWh.

In walk-forward scoring of the executable model on 27 complete November days,
mean absolute daily error was 1.41 kWh (deployed profile 6.19). For the
05:30–23:30 interval, prorating boundary hours, the equivalent figures were
1.51 and 5.27 kWh. The worst candidate shortfall was 8.64 kWh. Hourly absolute
error was 0.49 kWh in 609 hours with at most 1 kW root/branch disagreement,
and 0.94 kWh in the other 39. Individual-hour counter residuals themselves
are noisy. This supports the cumulative forecast for the sampled season;
it does not certify individual load steps or a peak-import safety bound.

A timing check used the last source timestamp already received by the midpoint
of each retained five-minute bin. Absolute root-minus-EV versus house-meter
disagreement exceeded 1 kW in 66/308 bins with timestamp age above six minutes,
and 210/2,770 fresher bins. It also occurred in 82/208 bins with a consecutive-bin
battery power change over 1.5 kW. The midpoint age is an indicator rather than a
timing correction for every reading in the bin. Moving the whole branch series
by one hour worsened November agreement in either direction. Retain these
events as ambiguous, including the 3 November incident whose source timestamps
had expired. Across the full November test set no high-error days were removed.
Winsorising each training clock-hour bin at its outer 10% changed the final
profile by a median 10 W (maximum 72 W) and increased peak-window mean absolute
error from 1.51 to 1.57 kWh. The ordinary mean is adequate for this use.

### House power mirror and forecast comparison

`sensor.house_power` mirrors the inverter integration's plant-level
`sensor.garage_inverter_telemetry_garage_inverter_plant_total_consumption_power`
in watts, including zero. It becomes unavailable when the source is nonnumeric.
It inherits the cloud sampling cadence. An old numeric sample remains visible
until the source changes or becomes unavailable.

The same 27 complete November days were rescored using each day's metered energy
and three ways to allocate it across hours. Each forecast used the preceding
42-day training window with a one-day reporting allowance.

| Hourly allocation in the offline profile builder | Mean absolute error, 05:30–23:30 | Worst underprediction |
| --- | ---: | ---: |
| Existing branch and battery balance with metered roof PV | 1.51 kWh | 8.64 kWh |
| House power | 2.17 kWh | 10.00 kWh |
| House power plus metered roof PV | 1.50 kWh | 8.55 kWh |

All three retain the same daily totals, so daily errors agree to rounding.
Directly integrating the unadjusted plant series averaged 1.62 kWh/day below
the effective-demand counter balance. In 144 hours with roof PV power above
500 W the mean shortfall was 0.48 kWh/hour. Below 5 W of roof PV, the plant
series averaged 0.08 kWh/hour above the balance over 399 hours. These
comparisons support keeping the live mirror literal and testing roof generation
separately in the usage model. The 0.01 kWh difference between the two
PV-aware allocation methods is too small to select a winner from this replay.
To reproduce the alternate profiles, use `--shape house-power` or
`--shape house-power-plus-pv` with the [offline builder](../scratch/household_usage_profile.py).

On 29 November 2026 the template was reloaded and both source and mirror read
347 W through the HA API. The backfill copied 2,352 hourly statistics from
21 August 18:00 UTC, 3,088 five-minute statistics from 19 November 04:15 UTC
and 1,693 retained state records from 19 November 04:13 UTC. Only pre-live
history was appended; nonnumeric raw states map to unavailable. Source and
mirror statistics were checked for equality before commit. Post-commit readback
confirmed identical September hourly aggregates and subsequent live updates.

### Offline reserve comparison, 29 November 2026

Use the improved demand forecast for all arms. The reference margin is 2 kWh of stored energy above the battery minimum for forced discharge. Natural house load following can use this margin. The preferred dynamic candidate keeps that margin until the remaining battery discharge deliverable before the next firm static opening falls below it. Before the opening, the candidate margin in stored kWh is the smaller of 2 and maximum AC discharge kW × remaining hours / discharge efficiency. Use the fixed margin during static charging. A provisional EV dispatch leaves the firm opening unchanged. V2 still plans its charging and discharging around dispatches in every arm.

At 5 kW and 95% discharge efficiency the reduction begins 22.8 minutes before the opening. At 15 minutes the margin is 1.32 kWh and at five minutes it is 0.44 kWh. The power term is deliberately conservative and includes all possible house discharge. Forecast demand already served by the battery reduces the discharge power available to cover a forecast miss. The broader experimental curves deducted that forecast commitment. The preferred candidate makes no deduction, retaining protection against errors in both consumption and PV forecasts. A future installation should use a credible upper discharge limit and the configured static tariff boundary.

October calibration used 23 complete local days from 7 October. For each decision horizon, take the worst cumulative stored-energy shortfall among eligible daytime starts for each day. Clip forecast and reconstructed net house demand separately to 0–5 kW, apply 95% discharge efficiency and use the same measured PV for both to isolate household error. The empirical 95th percentiles for 1, 2, 4 and 8 hours were 1.31, 1.57, 2.14 and 2.86 kWh. Corresponding values on 27 complete November days were 1.49, 1.70, 1.87 and 2.36 kWh. These small-sample percentiles describe daily maxima. They do not establish a constant failure probability. The disputed 3 November hour remains in the November summary, with gross daily consumption allocated using the branch-meter shape.

The two independent-start V2 replays cover 14 November 00:00–21 November 08:00 and 21 November 12:00–29 November 00:00 UTC. V2 replans from each policy's simulated state, as-of dispatches and the improved walk-forward load forecast. Historical daily energy is allocated by measured hourly load and then by five-minute branch balance within each hour. The first window settles timestamped EV power, the second five-minute EV power. Physical settlement follows the wiring: unforced battery output tracks the house branch and the EV is added at the root before pricing net import/export. The planning algorithm itself retains its existing EV model. PV forecast persistence, midpoint half-hour prices and historical authorization are replay approximations. Cloud command latency and failed writes are outside the simulation.

Tests compare peak import in every peak-priced half-hour. Gross increases sum positive differences without offsetting savings in other periods. Costs include import, export, simulated wear and closing stored energy valued at off-peak replacement cost. The stress case adds 3.5 kW of unexpected household demand from 22:30 to 23:30 every evening of the first capture. It is a sensitivity test with no assumed frequency.

| Rule, five-minute extra decision clock in final half-hour | Cost saving over the two recorded windows | Gross extra peak import in stress test |
| --- | ---: | ---: |
| Fixed 1 kWh | £1.03 | 2.751 kWh |
| Linear taper from 2 kWh at 1.31 kWh per hour remaining | £0.41 | 0.175 kWh |
| October percentile curve interpolated to 2.86 kWh | £0.29 | 16.442 kWh |
| Taper at physical discharge limit before static opening | £0.32 | 0.002 kWh |

The linear and percentile arms release the margin during an authorized cheap period. Their results reflect this choice and the curve together. The physical taper retains 2 kWh during an authorized dynamic period apart from its usual final approach to the static opening.

The final comparison adds one-minute decisions from 23:00 to 23:30, retaining normal publication and settlement events throughout each replay. The physical taper saved £0.16 across both windows and closed each at the same stored energy as fixed 2 kWh to reported precision. Across 413 peak half-hours, total peak import was 17.714 kWh versus 17.721 kWh fixed. Seven individual half-hours increased, by 0.0046 kWh in total and at most 0.0013 kWh in one half-hour. In the stress run the taper cost £0.20 more and added 0.0078 kWh across the intervals that worsened. Changing the last-half-hour decision cadence changes the economics. The evidence supports retaining fixed 2 kWh if any additional peak import is unacceptable. The physical taper is the candidate for a future trial if these small differences are acceptable. No reserve or forecast configuration was deployed by this investigation.

### Installed V2 usage profile and reserve taper

On 29 November 2026 V2 began fitting the recommended weekday/weekend profile from hourly Recorder statistics. The first planning request each local day refreshes the fit on the Recorder executor. A refresh failure retains the in-memory fit and retries after an hour. On a cold start the fallback is the verified 29 November profile. The legacy forecast keeps its original hourly values.

V2 uses the physical taper described above, with its observed AC discharge limit, configured discharge efficiency and configured reserve margin. If the forecast ends before a firm static opening is visible, the configured margin applies. The action sensor exposes the date of the last successful Recorder fit and the active plan's reserve margin in kWh. After the Core restart, the plan generated at 23:20:21 UTC used a fresh 29 November fit and a 0.834 kWh margin before the 23:30 opening. Native slot configuration was read back at 23:20:25 UTC.
