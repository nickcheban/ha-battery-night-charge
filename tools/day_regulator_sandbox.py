"""Sandbox replay (see docs/day-regulator-interval-sandbox.md).

Input: data/{load,pv,grid,soc,fc}.json — lists of ["YYYY-MM-DD HH:MM" (UTC), value]
exported per minute from InfluxDB (load/pv mean, grid min, soc/forecast last).

Original: replay of the day regulator (required SOC + recommendation) on 21-27.11.2026.

Per-minute battery model, 07:00-23:00 local each day, start SOC = actual at 07:00.
Schedule proxy = actual grid outages >= 45 min (half-hour slot off if >= 15 min off in it).
Forecast for a future slot = Solcast "power now" recorded at that time.
Variants: SBU all day (baseline), evaluation every 1 / 5 / 10 min, and 1 min + 5-min confirmation.
"""
import json, datetime as dt, sys

UTC_OFF = dt.timedelta(hours=2)
CAP = 13.3
FLOOR = 20.0
RESERVE = 30.0
CUTOFF = 18.0          # inverter cuts output (observed 26.10: ~18 %)
ETA = 0.92             # used inside the R calculation (same as template)
EFF = 0.95             # one-way efficiency in the battery model
LK = 1.2               # load margin
K = 0.8                # forecast derate
GRID_KW = 4500 / 1.14 / 1000
DEADBAND = 2           # % below R_charge before "charge" (0 = original rule)
HORIZON_MIN = None     # schedule visible only this many minutes ahead (None = all day)
MAX_CHG_KW = 60 * 53 / 1000
PROFILE = {0:707,1:666,2:550,3:451,4:440,5:540,6:620,7:729,8:802,9:851,10:845,11:782,12:720,13:701,14:753,15:748,16:800,17:752,18:725,19:861,20:972,21:882,22:766,23:715}


def load_series(name, start, end, default):
    raw = {t: v for t, v in json.load(open(f'data/{name}.json'))}
    out, last, t = {}, default, start
    while t <= end:
        k = t.strftime('%Y-%m-%d %H:%M')
        last = raw.get(k, last)
        out[t] = last
        t += dt.timedelta(minutes=1)
    return out

START = dt.datetime(2026, 11, 21, 5, 0)   # UTC
END = dt.datetime(2026, 11, 28, 9, 0)
load = load_series('load', START, END, 500)
pv = load_series('pv', START, END, 0)
grid = load_series('grid', START, END, 240)
soc_act = load_series('soc', START, END, 80)
fc = load_series('fc', START, END, 0)


def local(t):
    return t + UTC_OFF

# ---- schedule proxy: per local day, 48 chars ----
def build_schedule():
    off = {t: grid[t] < 200 for t in grid}
    # runs
    runlen = {}
    ts = sorted(off)
    i = 0
    while i < len(ts):
        if off[ts[i]]:
            j = i
            while j + 1 < len(ts) and off[ts[j + 1]]:
                j += 1
            L = j - i + 1
            for x in ts[i:j + 1]:
                runlen[x] = L
            i = j + 1
        else:
            i += 1
    sched = {}
    for t in ts:
        lt = local(t)
        day = lt.date()
        slot = lt.hour * 2 + (1 if lt.minute >= 30 else 0)
        sched.setdefault(day, [0] * 48)
        if off[t] and runlen.get(t, 0) >= 45:
            sched[day][slot] += 1
    return {d: ''.join('0' if c >= 15 else '1' for c in v) for d, v in sched.items()}

SCHED = build_schedule()


def snow_flags():
    """Automation S rule replayed: <15 % of forecast for 60 min (09:30-14:30) -> on; >40 % 30 min -> off."""
    flag, below, above, out = False, 0, 0, {}
    pv30 = []
    for t in sorted(pv):
        pv30.append(pv[t]); pv30 = pv30[-30:]
        a = sum(pv30) / len(pv30)
        f = fc[t]
        ratio = (a / f * 100) if f >= 300 else None
        lt = local(t)
        below = below + 1 if (ratio is not None and ratio < 15) else 0
        above = above + 1 if (ratio is not None and ratio > 40) else 0
        if not flag and below >= 60 and (dt.time(9, 30) <= lt.time() <= dt.time(14, 30)):
            flag = True
        if flag and (above >= 30 or pv[t] > 1500):
            flag = False
        out[t] = flag
    return out

SNOW = snow_flags()


def required(t_utc, alert=False):
    """Backward pass, same as sensor.required_soc_calc. Returns (R_hold %, R_charge %)."""
    lt = local(t_utc)
    sched = SCHED.get(lt.date(), '1' * 48)
    if HORIZON_MIN is not None:
        cut = lt + dt.timedelta(minutes=HORIZON_MIN)
        day0 = dt.datetime.combine(lt.date(), dt.time(0))
        sched = ''.join(ch if day0 + dt.timedelta(minutes=30 * j) < cut else '1' for j, ch in enumerate(sched))
    k = 0 if SNOW[t_utc] else K
    base_pct = max(FLOOR, RESERVE, 70 if alert else 0)
    base = base_pct / 100 * CAP
    floor_kwh = FLOOR / 100 * CAP
    h = c = base
    cur = lt.hour * 2 + (1 if lt.minute >= 30 else 0)
    midnight_utc = dt.datetime.combine(lt.date(), dt.time(0)) - UTC_OFF
    for j in range(45, cur - 1, -1):
        slot_utc = midnight_utc + dt.timedelta(minutes=30 * j)
        load_kw = PROFILE[(slot_utc + UTC_OFF).hour] * LK / 1000
        pv_kw = fc.get(slot_utc, 0) / 1000 * k
        frac = (1 - (lt.minute % 30) / 30) if j == cur else 1
        dth = 0.5 * frac
        if sched[j] != '1':
            net = (load_kw - pv_kw) * dth
            if net > 0:
                h += net / ETA; c += net / ETA
            else:
                h = max(base, h + net * ETA); c = max(floor_kwh, c + net * ETA)
        else:
            c = max(floor_kwh, c - max(GRID_KW - load_kw, 0) * ETA * dth)
    return round(h / CAP * 100), round(c / CAP * 100)


def recommend(prev, soc, h, c, grid_on):
    if not grid_on:
        return 'no_grid'
    if soc < c - DEADBAND:
        return 'charge'
    if prev == 'charge' and soc < h:
        return 'charge'
    if soc > h + 3:
        return 'battery'
    if prev == 'battery' and soc > h:
        return 'battery'
    return 'hold'


def run_day(day_local, variant):
    """variant: ('base',) | ('reg', interval_min, confirm_min)"""
    t = dt.datetime.combine(day_local, dt.time(7)) - UTC_OFF
    t_end = dt.datetime.combine(day_local, dt.time(23)) - UTC_OFF
    soc = soc_act[t]
    rec = 'battery'          # recommendation sensor state
    applied = 'battery'      # inverter mode actually applied
    pending, pending_since = None, None
    h = c = None
    m = dict(switches=0, grid_kwh=0.0, grid_chg_kwh=0.0, dark_min=0, min_soc_out=100.0,
             soc_23=None, evals=0, below_floor_grid=0, recalc_changes=0)
    minute = 0
    while t < t_end:
        g_on = grid[t] >= 200
        if variant[0] == 'reg':
            interval, confirm = variant[1], variant[2]
            if minute % interval == 0:
                m['evals'] += 1
                nh, nc = required(t)
                if (nh, nc) != (h, c):
                    m['recalc_changes'] += 1
                h, c = nh, nc
                rec = recommend(rec, soc, h, c, g_on)
            # apply with optional confirmation (like H0's "for: 5 min")
            if rec in ('battery', 'hold', 'charge') and rec != applied:
                if confirm == 0:
                    applied = rec; m['switches'] += 1; pending = None
                else:
                    if pending != rec:
                        pending, pending_since = rec, minute
                    elif minute - pending_since >= confirm:
                        applied = rec; m['switches'] += 1; pending = None
            else:
                pending = None
        mode = applied if variant[0] == 'reg' else 'battery'
        L = load[t] / 1000; P = pv[t] / 1000
        dth = 1 / 60
        if not g_on:
            net = L - P
            if net > 0:
                if soc > CUTOFF:
                    soc -= net * dth / EFF / CAP * 100
                else:
                    m['dark_min'] += 1
            else:
                soc += -net * dth * EFF / CAP * 100
            m['min_soc_out'] = min(m['min_soc_out'], soc)
        else:
            if mode == 'battery':
                net = L - P
                if net > 0:
                    if soc > FLOOR:
                        soc -= net * dth / EFF / CAP * 100
                    else:
                        m['grid_kwh'] += net * dth; m['below_floor_grid'] += 1
                else:
                    soc += -net * dth * EFF / CAP * 100
            elif mode == 'hold':
                net = L - P
                if net > 0:
                    m['grid_kwh'] += net * dth
                else:
                    soc += -net * dth * EFF / CAP * 100
            else:  # charge
                chg = min(max(GRID_KW - L, 0), MAX_CHG_KW) if soc < 99 else 0
                m['grid_kwh'] += (max(L - P, 0) + chg) * dth
                m['grid_chg_kwh'] += chg * dth
                soc += (chg + max(P - L, 0)) * dth * EFF / CAP * 100
        soc = min(soc, 100)
        t += dt.timedelta(minutes=1); minute += 1
    m['soc_23'] = round(soc, 1)
    m['min_soc_out'] = round(m['min_soc_out'], 1)
    return m


if __name__ == '__main__':
    days = [dt.date(2026, 11, d) for d in range(21, 28)]
    variants = {
        'SBU весь день (без регулятора)': ('base',),
        'каждую 1 мин': ('reg', 1, 0),
        'каждые 5 мин': ('reg', 5, 0),
        'каждые 10 мин': ('reg', 10, 0),
        '1 мин + подтверждение 5 мин': ('reg', 1, 5),
    }
    res = {}
    for name, v in variants.items():
        per = [run_day(d, v) for d in days]
        res[name] = per
    json.dump({n: [dict(p, day=str(d)) for p, d in zip(per, days)] for n, per in res.items()},
              open('results.json', 'w'), ensure_ascii=False, indent=1)
    hdr = f"{'вариант':34} {'перекл.':>7} {'сеть днём кВт·ч':>15} {'из них зарядка':>14} {'темно мин':>9} {'мин SOC в откл.':>15} {'SOC 23:00 ср':>12} {'пересчётов':>10}"
    print(hdr)
    for n, per in res.items():
        print(f"{n:34} {sum(p['switches'] for p in per):7d} {sum(p['grid_kwh'] for p in per):15.1f} {sum(p['grid_chg_kwh'] for p in per):14.1f} {sum(p['dark_min'] for p in per):9d} {min(p['min_soc_out'] for p in per):15.1f} {sum(p['soc_23'] for p in per)/len(per):12.1f} {sum(p['evals'] for p in per):10d}")
    print()
    for d_i, d in enumerate(days):
        line = f"{d.strftime('%d.%m')}: "
        line += ' | '.join(f"{n.split()[0] if n.startswith('каж') or n.startswith('1') else 'SBU'}{'' if not n.startswith('каж') else n.split()[1]}: sw={res[n][d_i]['switches']} dark={res[n][d_i]['dark_min']} min={res[n][d_i]['min_soc_out']} 23h={res[n][d_i]['soc_23']} grid={res[n][d_i]['grid_kwh']:.1f}" for n in res)
        print(line)
    print('\nschedule proxy:')
    for d in days:
        print(d, SCHED.get(d))
    print('snow minutes per day:', {str(d): sum(1 for t, f in SNOW.items() if f and local(t).date() == d) for d in days})
