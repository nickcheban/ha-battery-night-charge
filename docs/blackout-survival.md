# Living through a sudden blackout (v4.4)

## What happened
On 30.11 a scheduled outage (17:00–19:30) started at 16:33. From 14:00 to 16:33 the grid was there, but the battery sat at 44 %: the v4.3 blackout reserve was checked "for now" only (≈ 40 % in daytime), and the schedule pass allowed falling to the floor after the outage because the grid would return at 20:00. At 19:40 the battery was at 23 %. A sudden blackout right after would have switched the house off in the night.

## Criterion
The tariff does not matter. A sudden blackout must not switch the house off, at least with a reduced load (no kettle, oven, microwave). The battery must not fall below 19 %: below that the BMS disconnects it and it has to be "pushed" back.

## Solution
1. **Blackout reserve along the whole horizon.** 8 h in daytime, until 07:00 from 18:00 and at night (at most 12 h), 20 % left, no cap. It is a floor at the start of every future grid window until the morning, so when each scheduled outage ends the battery still has the reserve for that hour — charging happens ahead, while the grid is there.
2. **At night** the target is at least what the same calculation requires.
3. **Inverter off-grid cut-off SOC 20 %** (was 0 % / 40 V): the inverter drops the load before the BMS trips. Change it only while running on grid.

## Sandbox (25.10–30.11, 865 starts, "passed" = never below 19 %)
| Variant | Real load | Reduced load (fails) | Grid, kWh |
|---|---|---|---|
| v4.3: "for now", 4 h day, cap 55 %, 10 % left | 60.2 % | 73.2 % (232) | 419 |
| along the horizon, 4 h day, 20 % left | 89.6 % | 98.6 % (12) | 436 |
| **along the horizon, 8 h day, 20 % left (chosen)** | **93.4 %** | **99.8 % (2)** | 500 |
| along the horizon, 12 h day, 20 % left | 94.0 % | 99.9 % (1) | 504 |

Cost ≈ +2.2 kWh/day from the grid: the battery is kept near full, PV is used less on clear days. The remaining failures are the capacity itself (a 12-hour daytime blackout at full load).

Templates: [`helpers/blackout_reserve.yaml`](../helpers/blackout_reserve.yaml). Scripts: `tools/blackout_survival_sandbox.py`, `tools/blackout_survival_bms19.py`.
