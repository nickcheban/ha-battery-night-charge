# Winter: snow on the panels, scheduled outages and the night tariff (v4.1)

Status, 2026-11-28: **stage 1 is live** (snow flag, outage-schedule parser,
night target aware of snow), **stage 2 runs in shadow mode** (the day
regulator only reports what it would do). Stage 3 — letting it switch the
inverter — comes after a few days of shadow reports have been checked
against reality.

## The problem

Three things now overlap:

1. **The night tariff** — the battery is charged cheaply from 23:05 and
   should carry the house until the next 23:05.
2. **Scheduled outages** — the distribution operator publishes an hourly
   outage schedule (half-hour cells: on / off / "may be on") that can change
   several times a day, sometimes every 15–20 minutes.
3. **Snow on the panels** that cannot be cleared — the forecast promises a
   normal winter day, the array produces nothing.

### What the data showed (21–28 November)

| Day | SOC at 23:00 | PV, kWh |
|---|---|---|
| 21.11 | 21 % | ~5 |
| 22.11 | 44 % | ~16 |
| 23.11 | 28 % | ~6 |
| 24.11 | 33 % (27 % at 00:00) | ~11 |
| 25.11 | 23–24 % | ~8 |
| 26.11 | 50 % | ~7 |
| 27.11 | grid-charged by hand in the evening | ~0 (snow) |

House load between 07:00 and 23:00 is 12–13 kWh (0.6–1.5 kW in the
evening); usable capacity from 95 % to the 20 % floor is ~10 kWh. On any day
with less than ~4–5 kWh of PV the battery cannot reach 23:05, however well
the night target is computed. **This is a capacity limit, not a formula
bug** — so the fix is about *when* the battery is used, not *how much* is
charged at night.

### The blackout of 26 October

The grid went down at about 20:00 and came back at about 02:30–03:00 —
roughly 7 hours, unannounced. SOC at 20:00 was 39 %, the house drew
0.35–0.5 kW, and by 00:30 the battery was at 18–20 % (48.2 V). From ~01:30
there is no data at all: the inverter cut its output and the house was dark
for about an hour until the grid returned.

A 30 % daytime reserve (≈1.3 kWh above the floor) covers about 3 hours of
evening load; a 7-hour blackout needs ~40–45 %. Keeping that every day
costs daytime-tariff energy, so the higher reserve is tied to an **alert
mode** (manual switch, or automatically during an air-raid alert).

## What others do (research, November 2026)

- **Snow detection in Home Assistant.** One published approach detects snow
  once a day at 13:00 from the MPPT voltage of a high-voltage string (an
  unshaded string stays above ~700 V even under heavy cloud), gated by a
  24-hour average temperature below 5 °C, and stores the result in an
  `input_boolean` used to correct the next day's forecast.
- **A "snow on PV" switch for optimisers.** Victron Dynamic ESS users have
  asked for exactly this: a toggle that tells the planner not to count on
  solar because the panels are covered.
- **How snow clears.** Once the glass warms, melt-water lets snow slide off
  in sheets, so panels usually clear well before the ground — the flag must
  clear itself from measured generation, not from a timer.
- **Charging before a planned outage.** A Lithuanian Solis + HA project
  keeps planned outages in a calendar, starts grid charging at midnight on
  the outage day, raises the backup SOC to 100 % so the battery is not used
  while the grid is up, and restores everything afterwards. Its winter mode
  assumes minimal PV and keeps a winter reserve.
- **Outage schedules in HA.** Several community integrations import Ukrainian
  operators' schedules as calendars and sensors; for operators they do not
  cover, scraping the operator's page is the fallback (used here).
- **Full optimisers.** Predbat plans charge/discharge from forecasts and
  tariffs; this package stays narrower and tuned to one system.

## Design

### Snow (stage 1, live)

`input_boolean.pv_snow_covered`, set by automation S when actual PV
(30-minute average) stays below 15 % of the Solcast "power now" forecast
(≥ 300 W) for a full hour between 09:30 and 14:30 at below +3 °C, cleared
when PV is above 40 % of the forecast for 30 minutes or above 1500 W for
5 minutes. Power vs forecast works for any string voltage; the MPPT-voltage
method needs long high-voltage strings.

While the flag is on, the forecast multiplier is 0 in both the night target
and the day calculation. Files: `helpers/pv_snow_detection.yaml`,
`automations/automation_s_snow_detection.yaml`.

### Outage schedule (stage 1, live)

Scrape of the operator's page every 5 minutes → a 48-character string per
day (`1` on, `0` off, `m` maybe-on; **maybe-on counts as off**). Today's and
tomorrow's tables are told apart by date (tomorrow's appears at about
22:00–23:00). Every new version goes to Telegram once and is kept in the
recorder/InfluxDB — the operator's site keeps no history. Files:
`helpers/outage_schedule.yaml`, `automations/automation_p_outage_schedule.yaml`.

### Night target v3 (stage 1, live)

`sensor.target_soc_tonight` now multiplies profile load by
`input_number.load_margin` (1.2) and uses a forecast multiplier of 0 while
the snow flag is on. Setting the margin to 1.0 and the flag off gives the
v4.0 result exactly.

### Day regulator (stage 2 shadow → stage 3)

Principle: **use the battery during the day only down to what the rest of
the day needs; below that, run the house from the grid while the grid is
there; charge from the grid during the day only when the grid windows left
before the next outage are too short.** Holding is cheaper than discharging
and recharging at the same daytime rate: a round trip loses 10–15 %.

Every minute from 07:00 to 23:00 a backward pass over half-hour slots
(23:00 → now) computes two numbers (`helpers/sensor_required_soc.yaml`):

- **R_hold** — the SOC needed now if the battery is never charged from the
  grid again today (grid slots only "hold");
- **R_charge** — the SOC needed now if later grid windows are used for
  charging at the import-budget limit.

Both start from `max(floor, day emergency reserve 30 %, alert reserve 70 %
if alert mode)` at 23:00 and add (load × 1.2 − PV × k) / 0.92 for each slot
without grid. The recommendation (with hysteresis):

| Condition | Mode | Inverter |
|---|---|---|
| SOC > R_hold + 3 % (stays until ≤ R_hold) | battery | AUTONOMOUS + SOLAR_ONLY |
| R_charge ≤ SOC ≤ R_hold, grid present | hold | GRID_CHARGE + SOLAR_ONLY_STRICT |
| SOC < R_charge (charges up to R_hold), grid present | charge | GRID_CHARGE + SOLAR_AND_GRID, current via G |
| no grid | no_grid | unchanged |
| 23:00–07:00 | night | automations A–D |

Example, 28.11 at 10:45 with snow and SOC 85 %: outages 12:00–15:30 and
17:30–20:30 → R_hold 79 %, R_charge 20 %. The regulator would use the
battery down to 79 % before noon, hold after that, and not charge in the
daytime — the two-hour grid window between the outages is enough.

Stage 2 (now): automation H0 reports changes of the recommendation to
Telegram with the numbers and the actual inverter mode. Stage 3: automation
H switches the inverter; automation E's daytime branches (which return the
inverter to autonomous mode in daytime and so block daytime charging — E is
switched off in production for that reason) are handed over to H.

### v4.2 — protection layer V2 and night part (live)

The continuous sandbox showed that an always-on 30 % reserve buys grid in
daytime on days without outages (V1: 37.5 kWh daytime grid in 35 days vs
16.4 for the original logic). V2 keeps the reserve only when outages are
ahead today or snow is on: 29.0 kWh, still 0 minutes without power. The
night part (V3) adds the SOC needed at 07:00 for tomorrow's outages to the
night target when the forecast is bad: mornings below 50 % went from 6 to 3
for +2 kWh. Snow is now also detected from PV per lux: on 28.11 at noon the
array gave 0.006 W/lx against ≥ 0.3 W/lx on clear days. Helpers:
[`helpers/protection_layer_night.yaml`](../helpers/protection_layer_night.yaml).

## Open items

- Night target: include tomorrow's scheduled outages once the schedule for
  tomorrow is known (after ~23:00).
- Check SUB + "PV Only" in daytime on the reference inverter: house on grid,
  battery not discharged, PV still charging.
- Re-tune capacity, reserves and charge currents for the 2 × 16 kWh bank.

## Who did what

Led by the author: the system, the goals and every decision (including
"maybe-on counts as off", the 30 % reserve, the ×1.2 load margin and the
staged roll-out). Research, data analysis (InfluxDB), the blackout
reconstruction, the templates and automations and their checks against the
live Home Assistant were done with [Claude](https://claude.ai) (Anthropic).
