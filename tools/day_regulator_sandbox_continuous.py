"""Continuous sandbox (day + night, no daily reset) for the day regulator, 25.10-28.11.2026.

Input: data/{load,pv,grid,fc,soc}.json  — ["YYYY-MM-DD HH:MM" UTC, value], per minute
       (load/pv mean, grid min, Solcast power_now last; soc every 5 min, used for the start
       value and for validation), data/modes.json — inverter select history (validation only).

Policies
  night (all variants, as running in HA, E2 off):
    23:05 A2: deficit = (target - SOC) x cap > 0.5 kWh and grid -> grid charge, else battery
    B2: while charging, SOC >= min(target + 2, 95) -> battery          (checked every minute)
    C2: every 15 min, battery + deficit > 0.7 + grid -> charge; charging >= 30 min, deficit < 0.3 -> battery
    06:58 D2 -> battery
    grid charge power = import budget / meter corr. - load, max 60 A x 53 V (automation G)
    target = sensor v3: floor + max running balance (load x 1.2 - forecast x 0.8, 0 under snow)
             to the next 23:00 / 0.92 + 1.5 kWh, cap 95 %
  day 07:00-23:00:
    base   — battery (SBU) all day, as now without the regulator
    reg5   — day regulator, decision every 5 min + at once on grid return / snow flag change
    reg10  — the same every 10 min
    regulator: R_hold / R_charge backward pass (schedule = real outages >= 45 min),
               2 % dead band on entering charge, hysteresis +3 % for battery
Battery model: 13.3 kWh, floor 20 % (SBU falls back to grid), output cut at 18 % without grid,
               95 % one-way efficiency, 80 W inverter idle draw while on battery, PV surplus charges.
               Validated by replaying the real inverter modes: hourly SOC MAE 2.8 pp, bias +0.1 pp
               (re-anchored at 07:00 daily; 25.11 excluded — unexplained 20-30 pp gap).
Note: on this inverter SUB + 'PV Priority' DOES charge from the grid when PV is low; only 'PV Only' holds.
"""
import json, datetime as dt, sys
from collections import defaultdict

UTC_OFF = dt.timedelta(hours=2)
CAP, FLOOR, CUTOFF, EFF, ETA = 13.3, 20.0, 18.0, 0.95, 0.92
IDLE_W = 80          # inverter self-consumption from the battery (fitted on 25.10-28.11)
RESERVE, LK, K, DEADBAND = 30.0, 1.2, 0.8, 2.0
GRID_KW = 4500 / 1.14 / 1000
MAX_CHG_KW = 60 * 53 / 1000
PROFILE = {0:707,1:666,2:550,3:451,4:440,5:540,6:620,7:729,8:802,9:851,10:845,11:782,12:720,13:701,14:753,15:748,16:800,17:752,18:725,19:861,20:972,21:882,22:766,23:715}
START = dt.datetime(2026, 10, 25, 5, 0)     # 07:00 local
END = dt.datetime(2026, 11, 28, 5, 0)       # 07:00 local today
MIN = dt.timedelta(minutes=1)


def ffill(name, default):
    raw = {t: v for t, v in json.load(open(f'data/{name}.json'))}
    out, last, t = {}, default, START
    while t <= END + dt.timedelta(days=1):
        k = t.strftime('%Y-%m-%d %H:%M')
        last = raw.get(k, last)
        out[t] = last
        t += MIN
    return out

load = ffill('load', 500); pv = ffill('pv', 0); grid = ffill('grid', 240); fc = ffill('fc', 0)
soc_real = {dt.datetime.strptime(t, '%Y-%m-%d %H:%M'): v for t, v in json.load(open('data/soc.json'))}
loc = lambda t: t + UTC_OFF

# forecast per local hour (Wh) = mean of Solcast "power now" over that hour (near-perfect proxy)
fc_hour = defaultdict(float); _cnt = defaultdict(int)
for t, v in fc.items():
    h = loc(t).replace(minute=0)
    fc_hour[h] += v; _cnt[h] += 1
fc_hour = {h: fc_hour[h] / _cnt[h] for h in fc_hour}

# ---- schedule proxy: real outages >= 45 min, slot off if >= 15 min off ----
def build_schedule():
    ts = sorted(grid); off = [grid[t] < 200 for t in ts]; run = [0] * len(ts)
    i = 0
    while i < len(ts):
        if off[i]:
            j = i
            while j + 1 < len(ts) and off[j + 1]: j += 1
            for x in range(i, j + 1): run[x] = j - i + 1
            i = j + 1
        else: i += 1
    cnt = defaultdict(lambda: [0] * 48)
    for t, o, r in zip(ts, off, run):
        lt = loc(t)
        if o and r >= 45: cnt[lt.date()][lt.hour * 2 + lt.minute // 30] += 1
    return {d: ''.join('0' if c >= 15 else '1' for c in v) for d, v in cnt.items()}
SCHED = build_schedule()

# ---- snow flag, automation S rule ----
def snow_flags():
    flag, below, above, out, win = False, 0, 0, {}, []
    for t in sorted(pv):
        win.append(pv[t]); win = win[-30:]
        a = sum(win) / len(win); f = fc[t]
        ratio = a / f * 100 if f >= 300 else None
        below = below + 1 if ratio is not None and ratio < 15 else 0
        above = above + 1 if ratio is not None and ratio > 40 else 0
        lt = loc(t)
        if not flag and below >= 60 and dt.time(9, 30) <= lt.time() <= dt.time(14, 30): flag = True
        if flag and (above >= 30 or pv[t] > 1500): flag = False
        out[t] = flag
    return out
SNOW = snow_flags()


def night_target(t):
    """sensor.target_soc_tonight v4.1 (%)."""
    lt = loc(t); k = 0 if SNOW[t] else K
    h0 = lt.replace(minute=0, second=0)
    hours = 24 if lt.hour == 23 else 23 - lt.hour
    cum = mx = 0.0
    for i in range(hours):
        h = h0 + dt.timedelta(hours=i)
        frac = (1 - lt.minute / 60) if i == 0 else 1
        cum += (PROFILE[h.hour] * LK - fc_hour.get(h, 0) * k) * frac
        mx = max(mx, cum)
    total = min(FLOOR / 100 * CAP + mx / 1000 / ETA + 1.5, CAP * 0.95)
    return total / CAP * 100


def required(t):
    """sensor.required_soc_calc: (R_hold %, R_charge %)."""
    lt = loc(t); sched = SCHED.get(lt.date(), '1' * 48); k = 0 if SNOW[t] else K
    base = RESERVE / 100 * CAP; fl = FLOOR / 100 * CAP; h = c = base
    cur = lt.hour * 2 + lt.minute // 30
    day0 = dt.datetime.combine(lt.date(), dt.time(0))
    for j in range(45, cur - 1, -1):
        st = day0 + dt.timedelta(minutes=30 * j)
        load_kw = PROFILE[st.hour] * LK / 1000
        pv_kw = fc_hour.get(st.replace(minute=0), 0) / 1000 * k
        dth = 0.5 * ((1 - (lt.minute % 30) / 30) if j == cur else 1)
        if sched[j] != '1':
            net = (load_kw - pv_kw) * dth
            if net > 0: h += net / ETA; c += net / ETA
            else: h = max(base, h + net * ETA); c = max(fl, c + net * ETA)
        else:
            c = max(fl, c - max(GRID_KW - load_kw, 0) * ETA * dth)
    return h / CAP * 100, c / CAP * 100


def recommend(prev, soc, h, c):
    if soc < c - DEADBAND: return 'charge'
    if prev == 'charge' and soc < h: return 'charge'
    if soc > h + 3: return 'battery'
    if prev == 'battery' and soc > h: return 'battery'
    return 'hold'


def step(soc, mode, t, m, chg_kw_max=MAX_CHG_KW):
    """One minute of the battery model. mode: battery | hold | charge."""
    lt = loc(t); night = lt.hour >= 23 or lt.hour < 7
    L, P, d = load[t] / 1000, pv[t] / 1000, 1 / 60
    g = grid[t] >= 200
    tariff = 'night' if night else 'day'
    if not g:
        net = L - P
        if net > 0:
            if soc > CUTOFF: soc -= net * d / EFF / CAP * 100
            else: m['dark_min'] += 1; m['dark_t'].append(t)
        else: soc += -net * d * EFF / CAP * 100
        m['min_soc_out'] = min(m['min_soc_out'], soc)
    elif mode == 'battery':
        net = L - P
        if net > 0:
            if soc > FLOOR: soc -= net * d / EFF / CAP * 100
            else: m[f'grid_{tariff}'] += net * d; m['floor_min_' + tariff] += 1
        else: soc += -net * d * EFF / CAP * 100
    elif mode == 'hold':
        if L > P: m[f'grid_{tariff}'] += (L - P) * d
        else: soc += (P - L) * d * EFF / CAP * 100
    else:  # charge
        chg = min(max(GRID_KW - L, 0), chg_kw_max) if soc < 99.5 else 0
        m[f'grid_{tariff}'] += (max(L - P, 0) + chg) * d
        m[f'chg_{tariff}'] += chg * d
        soc += (chg + max(P - L, 0)) * d * EFF / CAP * 100
    if (not g or mode == 'battery') and soc > FLOOR - 2:
        soc -= IDLE_W / 1000 * d / CAP * 100
    return min(soc, 100.0), g


def new_metrics():
    return defaultdict(float, dark_min=0, dark_t=[], min_soc_out=100.0, switches_day=0,
                       soc07=[], soc23=[])


def simulate(day_policy, interval=5):
    soc = soc_real.get(START, 44.0)
    m = new_metrics(); mode = 'battery'; rec = 'battery'
    charging_since = None; target = None
    last_g = True; last_snow = False; minute_of_day = 0
    t = START
    while t < END:
        lt = loc(t); hm = (lt.hour, lt.minute)
        g_now = grid[t] >= 200
        if hm == (7, 0): m['soc07'].append((lt.date(), soc))
        if hm == (23, 0): m['soc23'].append((lt.date(), soc))
        day = 7 <= lt.hour < 23
        # ---------- night automations ----------
        if hm == (23, 5):
            target = night_target(t)
            deficit = (target - soc) / 100 * CAP
            mode = 'charge' if deficit > 0.5 and g_now else 'battery'
            charging_since = t if mode == 'charge' else None
        elif (lt.hour >= 23 and hm >= (23, 5)) or (lt.hour < 7 and hm < (6, 58)):
            if lt.minute % 15 == 0 or target is None:
                target = night_target(t)
            deficit = (target - soc) / 100 * CAP
            if mode == 'charge' and soc >= min(target + 2, 95):               # B2
                mode = 'battery'; charging_since = None
            elif lt.minute % 15 == 0:                                         # C2 (+15-min tick)
                if mode == 'battery' and deficit > 0.7 and g_now:
                    mode = 'charge'; charging_since = t
                elif mode == 'charge' and deficit < 0.3 and g_now and charging_since and t - charging_since >= dt.timedelta(minutes=30):
                    mode = 'battery'; charging_since = None
        elif hm == (6, 58):
            mode = 'battery'; rec = 'battery'                                 # D2
        # ---------- day regulator ----------
        if day and day_policy != 'base':
            event = (g_now and not last_g) or (SNOW[t] != last_snow)
            mod = lt.hour * 60 + lt.minute
            if g_now and (mod % interval == 0 or event):
                h, c = required(t)
                new = recommend(rec if rec != 'no_grid' else mode, soc, h, c)
                rec = new
                if new != mode:
                    mode = new; m['switches_day'] += 1
        last_g, last_snow = g_now, SNOW[t]
        soc, _ = step(soc, mode, t, m)
        t += MIN
    return m


def replay_actual():
    """Validation: drive the battery model with the real inverter modes, compare with real SOC."""
    ev = [(dt.datetime.strptime(s, '%Y-%m-%dT%H:%M:%S') if 'T' in s else dt.datetime.strptime(s, '%Y-%m-%d %H:%M:%S'), e, v)
          for s, e, v in json.load(open('data/modes.json'))]
    o, c = 'PV-Battery-Utility', 'PV Priority'
    soc = soc_real.get(START, 44.0); m = new_metrics(); i = 0; t = START; errs = []
    g_switch = dt.datetime(2026, 11, 17, 17, 0)   # G live, 60 A max
    while t < END:
        while i < len(ev) and ev[i][0] <= t:
            if ev[i][1] == 'o': o = ev[i][2]
            else: c = ev[i][2]
            i += 1
        mode = 'battery' if o == 'PV-Battery-Utility' else ('hold' if c == 'PV Only' else 'charge')   # SUB + PV Priority charges from grid too
        soc, _ = step(soc, mode, t, m, MAX_CHG_KW if t >= g_switch else 30 * 53 / 1000)
        if t in soc_real and t.minute % 60 == 0:
            if loc(t).date() != dt.date(2026, 11, 25): errs.append(soc - soc_real[t])
            soc_real_t = soc_real[t]
            if loc(t).hour == 7: soc = soc_real_t       # re-anchor once a day to avoid drift
        t += MIN
    return errs


def summarize(name, m):
    s07 = [v for _, v in m['soc07']]; s23 = [v for _, v in m['soc23']]
    events = []
    if m['dark_t']:
        start = prev = m['dark_t'][0]
        for x in m['dark_t'][1:] + [None]:
            if x is None or x - prev > dt.timedelta(minutes=2):
                events.append((loc(start).strftime('%d.%m %H:%M'), int((prev - start).total_seconds() / 60) + 1))
                start = x
            prev = x if x else prev
    return dict(name=name,
                grid_day=round(m['grid_day'], 1), grid_night=round(m['grid_night'], 1),
                chg_day=round(m['chg_day'], 1), chg_night=round(m['chg_night'], 1),
                dark_min=m['dark_min'], dark_events=events,
                min_soc_out=round(m['min_soc_out'], 1),
                soc07_avg=round(sum(s07) / len(s07), 1), soc07_lt50=sum(1 for v in s07 if v < 50),
                soc07_lt30=sum(1 for v in s07 if v < 30),
                soc23_avg=round(sum(s23) / len(s23), 1), soc23_lt25=sum(1 for v in s23 if v < 25),
                switches_day=m['switches_day'],
                floor_day_min=m['floor_min_day'])


if __name__ == '__main__':
    errs = replay_actual()
    import statistics as st
    print(f'validation: {len(errs)} hourly points, mean err {st.mean(errs):+.1f} pp, MAE {st.mean(abs(e) for e in errs):.1f} pp, p90 |err| {sorted(abs(e) for e in errs)[int(len(errs)*0.9)]:.1f} pp')
    res = [summarize('base', simulate('base')), summarize('reg5', simulate('reg', 5)), summarize('reg10', simulate('reg', 10))]
    json.dump(res, open('results.json', 'w'), ensure_ascii=False, indent=1, default=str)
    for r in res:
        print(r)
    print('schedule days:', len(SCHED), ' snow minutes:', sum(SNOW.values()))
