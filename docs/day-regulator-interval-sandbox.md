# Sandbox: how often should the day regulator decide? (1 / 5 / 10 / 15 min)

Run on 2026-11-28, before the day regulator (v4.1, shadow mode) is allowed to
switch the inverter. Script: [`tools/day_regulator_sandbox.py`](../tools/day_regulator_sandbox.py).

## Method

- One week of real data (21–27 November), per minute: house load, PV,
  grid voltage, SOC, Solcast "power now".
- Minute-by-minute battery model, 07:00–23:00 only; each day starts from the
  real SOC at 07:00. 13.3 kWh, 20 % floor, inverter output cut at 18 %,
  95 % one-way efficiency, grid charging = import budget − load (≤ 60 A).
- **Schedule proxy:** the real outages of ≥ 45 min; a half-hour slot is "off"
  if the grid was missing for ≥ 15 min of it. Short relay trips stay out of
  the schedule and act as unscheduled outages. The week had 17 daytime
  scheduled outages of 1–3.5 h.
- Forecast for a slot = Solcast "power now" recorded at that time (close to a
  perfect forecast). Snow flag replayed with automation S's rule (fired on
  27.11 only).
- R_hold / R_charge and the recommendation use the same logic as
  `helpers/sensor_required_soc.yaml`; the mode is applied as soon as the
  recommendation changes (as the stage-3 regulator will).

## Results, 7 days, schedule known in advance

| Variant | Inverter switches | Daytime grid, kWh | of which charging | Minutes dark | Min SOC in outages | SOC at 23:00, avg | Evaluations |
|---|---|---|---|---|---|---|---|
| Autonomous all day (no regulator) | 0 | 6.4 | 0 | 0 | 18.8 % | 31.5 % | — |
| every 1 min | 19 | 13.7 | 0.5 | 0 | 25.8 % | 37.8 % | 6720 |
| every 5 min | 15 | 14.0 | 0.5 | 0 | 25.3 % | 38.1 % | 1344 |
| every 10 min | 13 | 13.8 | 0.4 | 0 | 25.3 % | 37.9 % | 672 |
| every 15 min | 11 | 14.0 | 0.4 | 0 | 24.5 % | 38.1 % | 448 |
| 1 min + 5 min confirmation | 13 | 13.3 | 0.1 | 0 | 24.9 % | 37.4 % | 6720 |

With a 2 % dead band on entering "charge": 15 / 13 / 12 / 10 switches for
1 / 5 / 10 / 15 min, the same protection, daytime charging 0.3 / 0.2 / 0.0 /
0.0 kWh.

### Stress: the schedule becomes known late (with the 2 % dead band)

| Known ahead | 1 min | 5 min | 10 min | 15 min |
|---|---|---|---|---|
| 60 min — min SOC in outages | 22.4 % | 22.4 % | 22.4 % | 21.5 % |
| 30 min — min SOC in outages | 21.3 % | 20.8 % | 20.8 % | 20.8 % |

No variant left the house dark; without the regulator the battery got within
0.8 % of the inverter's cut-off.

## Findings

- Protection barely depends on the interval: 1, 5 and 10 minutes give the
  same minimum SOC during outages; 15 minutes starts to lag when the schedule
  arrives late.
- Every minute gives the most inverter switches with no benefit — short
  battery↔hold swings at a threshold and pointless minutes of charging just
  before 23:00.
- **Bug found:** between 22:00 and 23:00 no grid windows are left, R_charge
  rises to R_hold, and the regulator starts daytime-tariff "charging" for a
  few minutes half an hour before the night tariff. Fixed by a 2 % dead band
  on entering "charge" (or no daytime charging after 22:30).
- Cost of the regulator: +7 kWh of daytime grid per week, but +6 percentage
  points at 23:00 on average (≈ 5.9 kWh moved from the night to the day
  tariff) and a 25 % instead of 18.8 % minimum during outages.
- Home Assistant load is negligible either way: the backward pass is at most
  46 slots; the whole sandbox (6720 evaluations × 5 variants) runs in 0.7 s
  in Python. Recorder writes happen only on change: ~90 R changes per day at
  1 min, ~66 at 5 min, ~42 at 10 min.

## Recommendation

- Keep the R sensors per-minute (cheap, useful for graphs).
- Decide every **5 minutes** (the same cadence as the outage-schedule poll),
  plus immediately on events: new schedule version, alert, snow flag, grid
  back.
- Add the 2 % dead band on entering "charge".

## Limitations

The schedule proxy is perfect knowledge of the real outages, the forecast is
close to perfect, the night is not modelled, and it is one week of data.

---

# Continuous run, 25 Oct – 28 Nov 2026 (day + night, no daily reset)

Script: [`tools/day_regulator_sandbox_continuous.py`](../tools/day_regulator_sandbox_continuous.py).

The one-week run above reset the battery to its real SOC every morning, so
nothing carried over the night. This run is continuous over 34 days (07:00
25 Oct → 07:00 28 Nov): the night automations are modelled as they run now
(A at 23:05, B stop at target + 2 %, C every 15 min, D at 06:58, G current
limit; E switched off), with the v4.1 night target (×1.2 load, snow → no PV).

**Model check.** Replaying the real inverter-mode history through the battery
model and comparing with the real SOC (hourly, re-anchored at 07:00):
MAE 2.8 pp, bias +0.1 pp, p90 7.2 pp over 403 points, with 95 % one-way
efficiency and an 80 W inverter idle draw while on battery (one day with an
unexplained 20–30 pp gap excluded). Side finding: on this inverter
grid-priority output + "PV Priority" **does** charge from the grid when PV is
low — only "PV Only" holds the battery idle.

| | No regulator | Regulator, 5 min | Regulator, 10 min |
|---|---|---|---|
| House dark, minutes (events) | 397 (6) | 0 | 0 |
| Min SOC during outages | 17.8 % | 23.5 % | 23.5 % |
| SOC at 23:00, avg (evenings < 25 %) | 33.1 % (13) | 37.5 % (0) | 37.3 % (1) |
| SOC at 07:00, avg (mornings < 50 %) | 73.1 % (4) | 73.2 % (5) | 73.3 % (6) |
| Grid, day / night, kWh | 16.4 / 356.7 | 37.5 / 338.9 | 35.7 / 340.5 |
| Grid total, kWh | 373.1 | 376.4 | 376.2 |
| Daytime switches | 0 | 36 | 34 |

Without the regulator — the current configuration with E switched off and no
manual intervention — the house would have gone dark six times, including the
night of the 26 Oct blackout. The regulator moves ~20 kWh a month from the
night to the day tariff; total grid energy is almost unchanged.

**Schedule knowledge matters more than the interval** (regulator every 5 min):

| Schedule known | Reserve 30 % | 40 % | 50 % |
|---|---|---|---|
| in advance | 0 min dark | 0 | 0 |
| 60 min ahead | 181 min (5) | 44 min (3) | 0 |
| not at all | 261 min (5) | 162 min (4) | 8 min (1) |

Every +10 % of daytime reserve costs about 20–25 kWh a month of daytime grid
(the same amount less at night). Sudden outages are better covered by the
alert mode (70 % on an air-raid alert or by hand) than by a permanently high
reserve. Open risk: after 23:00 the regulator is inactive; a blackout that
starts before the 23:05 night charge (26 Oct) is carried only by what is left.
