# Earlier export and confirmed reserve refills

Operating cost in pence, lower is better. Rule 1 breaks exact forecast cost ties between the same candidates as the baseline. The earlier trajectory must match closing stored energy and total battery export and must never fall behind on cumulative battery export. Rule 2 allows only confirmed refill energy to fund a forced export. Both switches belong to the offline comparison. The baseline uses the live planner directly. The experimental surplus preference and discharge premium are disabled in every arm.

| Replay | Unchanged | 1 earlier export | 2 confirmed refill | 1 + 2 |
|---|---:|---:|---:|---:|
| 12–20 Nov, unlimited EV | 563.714 | 563.714 | 563.646 | 563.646 |
| 21–29 Nov, unlimited EV | 796.556 | 796.556 | 814.318 | 814.318 |
| 18 scored days, unlimited EV | 1360.270 | 1360.270 | 1377.963 | 1377.963 |
| 12–20 Nov, assumed 75% arrival SOC | 556.549 | 556.549 | 556.431 | 556.431 |
| 21–29 Nov, assumed 75% arrival SOC | 825.672 | 825.672 | 825.672 | 825.672 |
| 18 scored days, assumed 75% arrival SOC | 1382.221 | 1382.221 | 1382.103 | 1382.103 |
| 30 Oct–12 Nov, hindsight sensitivity | 1302.922 | 1302.922 | 1318.285 | 1318.285 |
| Five November evenings, alternate household profile | 1804.679 | 1804.679 | 1791.089 | 1791.089 |

The evenings overlap the detailed panels. Both EV assumptions settle against the same measured use. The 13-day case supplies future measured conditions and approximates dynamic permission. Its event cadence is the original historical harness. The main panels use common external events and the as-of recorded permission expiry.

## Daily costs, unlimited EV

| Replay | Unchanged | 1 earlier export | 2 confirmed refill | 1 + 2 |
|---|---:|---:|---:|---:|
| 12 Nov | 19.462 | 19.462 | 19.462 | 19.462 |
| 13 Nov | 15.957 | 15.957 | 16.283 | 16.283 |
| 14 Nov | -72.491 | -72.491 | -73.553 | -73.553 |
| 15 Nov | 68.305 | 68.305 | 68.972 | 68.972 |
| 16 Nov | 95.616 | 95.616 | 95.616 | 95.616 |
| 17 Nov | 199.946 | 199.946 | 199.946 | 199.946 |
| 18 Nov | -54.702 | -54.702 | -54.702 | -54.702 |
| 19 Nov | 131.091 | 131.091 | 131.091 | 131.091 |
| 20 Nov | 160.531 | 160.531 | 160.531 | 160.531 |

Panel starting 12 Nov had 1042 decisions per arm. Closing energies in table order were 14.046138, 14.046138, 14.046138, 14.046138 kWh.

| Replay | Unchanged | 1 earlier export | 2 confirmed refill | 1 + 2 |
|---|---:|---:|---:|---:|
| 21 Nov | -47.981 | -47.981 | -47.981 | -47.981 |
| 22 Nov | 405.578 | 405.578 | 405.578 | 405.578 |
| 23 Nov | -52.559 | -52.559 | -52.559 | -52.559 |
| 24 Nov | 99.885 | 99.885 | 99.885 | 99.885 |
| 25 Nov | 85.901 | 85.901 | 85.901 | 85.901 |
| 26 Nov | 0.268 | 0.268 | 0.268 | 0.268 |
| 27 Nov | 28.899 | 28.899 | 28.899 | 28.899 |
| 28 Nov | 387.200 | 387.200 | 387.200 | 387.200 |
| 29 Nov | -110.635 | -110.635 | -92.874 | -92.874 |

Panel starting 21 Nov had 1019 decisions per arm. Closing energies in table order were 5.754694, 5.754694, 7.576425, 7.576425 kWh.

## Daily costs, assumed 75% arrival SOC

| Replay | Unchanged | 1 earlier export | 2 confirmed refill | 1 + 2 |
|---|---:|---:|---:|---:|
| 12 Nov | 11.122 | 11.122 | 11.122 | 11.122 |
| 13 Nov | 22.995 | 22.995 | 22.995 | 22.995 |
| 14 Nov | -72.451 | -72.451 | -73.236 | -73.236 |
| 15 Nov | 68.305 | 68.305 | 68.972 | 68.972 |
| 16 Nov | 92.123 | 92.123 | 92.123 | 92.123 |
| 17 Nov | 198.260 | 198.260 | 198.260 | 198.260 |
| 18 Nov | -53.312 | -53.312 | -53.312 | -53.312 |
| 19 Nov | 117.025 | 117.025 | 117.025 | 117.025 |
| 20 Nov | 172.481 | 172.481 | 172.481 | 172.481 |

Panel starting 12 Nov had 1042 decisions per arm. Closing energies in table order were 14.046138, 14.046138, 14.046138, 14.046138 kWh.

| Replay | Unchanged | 1 earlier export | 2 confirmed refill | 1 + 2 |
|---|---:|---:|---:|---:|
| 21 Nov | -47.981 | -47.981 | -47.981 | -47.981 |
| 22 Nov | 405.578 | 405.578 | 405.578 | 405.578 |
| 23 Nov | -35.416 | -35.416 | -35.416 | -35.416 |
| 24 Nov | 99.885 | 99.885 | 99.885 | 99.885 |
| 25 Nov | 90.326 | 90.326 | 90.326 | 90.326 |
| 26 Nov | 0.268 | 0.268 | 0.268 | 0.268 |
| 27 Nov | 28.899 | 28.899 | 28.899 | 28.899 |
| 28 Nov | 354.508 | 354.508 | 354.508 | 354.508 |
| 29 Nov | -70.396 | -70.396 | -70.396 | -70.396 |

Panel starting 21 Nov had 1019 decisions per arm. Closing energies in table order were 7.576425, 7.576425, 7.576425, 7.576425 kWh.

## Following the second panel past midnight

Each arm continued running itself for seven more hours with the same decision clock, forecasts and physical inputs. Values below include the preceding nine days. Rows show the first half-hour endpoint within one installable energy step (0.321536 kWh), and the end of available follow-up.

| Replay | Unchanged | 1 earlier export | 2 confirmed refill | 1 + 2 |
|---|---:|---:|---:|---:|
| unlimited EV, 05:30 UTC | 987.374 | 987.374 | 992.313 | 992.313 |
| unlimited EV, 07:00 UTC | 913.666 | 913.666 | 918.605 | 918.605 |
| assumed 75% arrival SOC, 00:30 UTC | 843.021 | 843.021 | 843.021 | 843.021 |
| assumed 75% arrival SOC, 07:00 UTC | 929.959 | 929.959 | 929.959 | 929.959 |

By 05:30 on 30 November the unlimited-EV reserve arms held 32.154 kWh and the other arms held 31.880 kWh. The additional cost had fallen from 17.762p at midnight to 4.939p. The 0.274 kWh and 4.939p differences persisted through 07:00, the last endpoint with a full forecast tail. Under finite EV all arms closed the later panel and its follow-up with equal energy.

## Synthetic dispatch stress cases

| Replay | Unchanged | 1 earlier export | 2 confirmed refill | 1 + 2 |
|---|---:|---:|---:|---:|
| 26-as-published | 384.657 | 384.657 | 389.356 | 389.356 |
| 26-extended | 420.510 | 420.510 | 420.510 | 420.510 |
| 26-moved | 433.174 | 433.174 | 433.174 | 433.174 |
| 26-withdrawn | 255.314 | 255.314 | 255.314 | 255.314 |
| 53-as-published | 302.591 | 302.591 | 302.591 | 302.591 |
| 53-extended | 358.219 | 358.219 | 358.219 | 358.219 |
| 53-moved | 383.774 | 383.774 | 383.774 | 383.774 |
| 53-withdrawn | 147.886 | 147.886 | 147.886 | 147.886 |
| 92-as-published | 206.821 | 206.821 | 206.821 | 206.821 |
| 92-extended | 275.885 | 275.885 | 275.885 | 275.885 |
| 92-moved | 296.508 | 296.508 | 304.516 | 304.516 |
| 92-withdrawn | 23.476 | 23.476 | 23.476 | 23.476 |

Reproduce the main panels with the command in the recorder fixture README. Household load is modelled and prices settle at half-hour midpoints. The synthetic panel uses the twelve SOC and dispatch scenarios in discharge_pressure.synthetic_cases and the same four planner configurations. No inventory adjustment is included in operating cost.
