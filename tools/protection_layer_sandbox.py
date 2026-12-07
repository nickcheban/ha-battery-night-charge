"""Outage-aware protection layer on top of the original "solar + night tariff" logic.

Builds on sandbox.py (same data, battery model, night automations A/B/C/D/G).
Variants, all continuous 25.10-28.11, decision every 5 min:
  V0  no regulator (current production, E2 off)
  V1  day regulator, reserve 30 % always
  V2  day regulator, reserve 30 % only when outages are still ahead today (else floor 20 %)
  V3  V2 + night part:
        - night target = max(original target, R_hold for tomorrow 07:00 from tomorrow's schedule)
        - evening: the day backward pass ends at 23:00 with max(base, need23), where need23 is
          what must be in the battery at 23:00 to reach the night target by 07:00 given tonight's
          grid windows (charging only in grid slots; outage slots discharge)
        - layer active only if outages ahead (today / tonight / tomorrow) or snow
  V3-late: V3 but the schedule is visible only 60 min ahead (tomorrow unknown at 23:05)
"""
import sys, datetime as dt, json
sys.path.insert(0, '.')
import sandbox as S

DAY_SLOTS = range(14, 46)            # 07:00 .. 22:30 slot starts


def sched_for(day, now_local=None, horizon=None):
    s = S.SCHED.get(day, '1' * 48)
    if horizon is None or now_local is None:
        return s
    day0 = dt.datetime.combine(day, dt.time(0))
    cut = now_local + dt.timedelta(minutes=horizon)
    return ''.join(ch if day0 + dt.timedelta(minutes=30 * j) < cut else '1' for j, ch in enumerate(s))


def slot_list(start_local, end_local, now_local=None, horizon=None):
    """[(slot_start_local, off_bool)] for half-hour slots in [start, end)."""
    out, t = [], start_local
    while t < end_local:
        sc = sched_for(t.date(), now_local, horizon)
        out.append((t, sc[t.hour * 2 + t.minute // 30] != '1'))
        t += dt.timedelta(minutes=30)
    return out


def backward(slots, end_h, end_c, base, snow, first_frac=1.0, charge_in_grid=True):
    """Backward pass. Returns (need_hold, need_charge) in kWh at the first slot."""
    k = 0 if snow else S.K
    fl = S.FLOOR / 100 * S.CAP
    h, c = end_h, end_c
    for i in range(len(slots) - 1, -1, -1):
        st, off = slots[i]
        load_kw = S.PROFILE[st.hour] * S.LK / 1000
        pv_kw = S.fc_hour.get(st.replace(minute=0), 0) / 1000 * k
        dth = 0.5 * (first_frac if i == 0 else 1)
        if off:
            net = (load_kw - pv_kw) * dth
            if net > 0:
                h += net / S.ETA; c += net / S.ETA
            else:
                h = max(base, h + net * S.ETA); c = max(fl, c + net * S.ETA)
        else:
            if charge_in_grid:
                c = max(fl, c - max(S.GRID_KW - load_kw, 0) * S.ETA * dth)
    return h, c


def outages_ahead(lt, horizon):
    """Any scheduled outage from now to tomorrow 23:00 (as far as visible)."""
    end = dt.datetime.combine(lt.date() + dt.timedelta(days=1), dt.time(23))
    start = lt.replace(minute=(lt.minute // 30) * 30, second=0, microsecond=0)
    return any(off for _, off in slot_list(start, end, lt, horizon))


def tomorrow_hold_need(lt, horizon, snow):
    """R_hold at 07:00 tomorrow (kWh) from tomorrow's schedule — what the night must deliver."""
    d1 = lt.date() + (dt.timedelta(days=1) if lt.hour >= 7 else dt.timedelta(0))
    sl = slot_list(dt.datetime.combine(d1, dt.time(7)), dt.datetime.combine(d1, dt.time(23)), lt, horizon)
    active = any(off for _, off in sl)
    base = (S.RESERVE if active else S.FLOOR) / 100 * S.CAP
    h, _ = backward(sl, base, base, base, snow)
    return h if active else 0.0


def night_need23(lt, target_kwh, horizon, snow):
    """kWh needed at 23:00 so that charging in tonight's grid windows reaches target by 07:00."""
    d = lt.date() if lt.hour >= 7 else lt.date() - dt.timedelta(days=1)
    sl = slot_list(dt.datetime.combine(d, dt.time(23)), dt.datetime.combine(d + dt.timedelta(days=1), dt.time(7)), lt, horizon)
    _, c = backward(sl, target_kwh, target_kwh, S.FLOOR / 100 * S.CAP, snow)
    return c


class Layer:
    def __init__(self, variant, horizon=None):
        self.v = variant; self.h = horizon

    def active(self, t):
        if self.v == 'V1':
            return True
        lt = S.loc(t)
        return S.SNOW[t] or outages_ahead(lt, self.h)

    def night_target(self, t):
        tgt = S.night_target(t)
        if self.v in ('V3',):
            lt = S.loc(t)
            need = tomorrow_hold_need(lt, self.h, S.SNOW[t])
            tgt = max(tgt, min(need / S.CAP * 100, 95))
        return tgt

    def required(self, t):
        lt = S.loc(t)
        act = self.active(t)
        base = ((S.RESERVE if act else S.FLOOR) if self.v != 'V1' else S.RESERVE) / 100 * S.CAP
        start = lt.replace(minute=(lt.minute // 30) * 30, second=0, microsecond=0)
        end = dt.datetime.combine(lt.date(), dt.time(23))
        sl = slot_list(start, end, lt, self.h)
        end_val = base
        if self.v == 'V3' and act:
            tgt = self.night_target(t) / 100 * S.CAP
            end_val = max(base, night_need23(lt, tgt, self.h, S.SNOW[t]))
        frac = 1 - (lt.minute % 30) / 30
        h, c = backward(sl, max(base, end_val if self.v == 'V3' else base), end_val, base, S.SNOW[t], frac)
        # hold must at least keep the evening need too (no day charging needed if held)
        return h / S.CAP * 100, c / S.CAP * 100


def simulate(variant, horizon=None):
    """Copy of sandbox.simulate with pluggable night target and required()."""
    L = Layer(variant, horizon) if variant != 'V0' else None
    soc = S.soc_real.get(S.START, 44.0)
    m = S.new_metrics(); mode = 'battery'; rec = 'battery'
    charging_since = None; target = None; last_g = True; last_snow = False
    active_days = set(); quiet_day_grid = 0.0; t = S.START
    while t < S.END:
        lt = S.loc(t); hm = (lt.hour, lt.minute); g_now = S.grid[t] >= 200
        if hm == (7, 0): m['soc07'].append((lt.date(), soc))
        if hm == (23, 0): m['soc23'].append((lt.date(), soc))
        day = 7 <= lt.hour < 23
        tgt_fn = (L.night_target if L else S.night_target)
        if hm == (23, 5):
            target = tgt_fn(t)
            mode = 'charge' if (target - soc) / 100 * S.CAP > 0.5 and g_now else 'battery'
            charging_since = t if mode == 'charge' else None
        elif (lt.hour >= 23 and hm >= (23, 5)) or (lt.hour < 7 and hm < (6, 58)):
            if lt.minute % 15 == 0 or target is None:
                target = tgt_fn(t)
            deficit = (target - soc) / 100 * S.CAP
            if mode == 'charge' and soc >= min(target + 2, 95):
                mode = 'battery'; charging_since = None
            elif lt.minute % 15 == 0:
                if mode == 'battery' and deficit > 0.7 and g_now:
                    mode = 'charge'; charging_since = t
                elif mode == 'charge' and deficit < 0.3 and g_now and charging_since and t - charging_since >= dt.timedelta(minutes=30):
                    mode = 'battery'; charging_since = None
        elif hm == (6, 58):
            mode = 'battery'; rec = 'battery'
        if day and L:
            event = (g_now and not last_g) or (S.SNOW[t] != last_snow)
            mod = lt.hour * 60 + lt.minute
            if g_now and (mod % 5 == 0 or event):
                if L.v == 'V1' or L.active(t):
                    active_days.add(lt.date())
                h, c = L.required(t)
                new = S.recommend(rec if rec != 'no_grid' else mode, soc, h, c)
                rec = new
                if new != mode:
                    mode = new; m['switches_day'] += 1
        last_g, last_snow = g_now, S.SNOW[t]
        before = m['grid_day']
        soc, _ = S.step(soc, mode, t, m)
        if day and lt.date() not in S.SCHED_DAYS_WITH_OUTAGES:
            quiet_day_grid += m['grid_day'] - before
        t += S.MIN
    r = S.summarize(variant, m)
    r['active_days'] = len(active_days)
    r['quiet_day_grid'] = round(quiet_day_grid, 1)
    return r


S.SCHED_DAYS_WITH_OUTAGES = {d for d, s in S.SCHED.items() if '0' in s[14:46]}

if __name__ == '__main__':
    rows = [simulate('V0'), simulate('V1'), simulate('V2'), simulate('V3'), dict(simulate('V3', 60), name='V3-late60')]
    keys = ['name', 'grid_day', 'chg_day', 'grid_night', 'dark_min', 'dark_events', 'min_soc_out', 'soc07_avg', 'soc07_lt50',
            'soc23_avg', 'soc23_lt25', 'switches_day', 'active_days', 'quiet_day_grid']
    for r in rows:
        print({k: r.get(k) for k in keys})
    json.dump(rows, open('layer_results.json', 'w'), ensure_ascii=False, indent=1, default=str)
    days = sorted({S.loc(t).date() for t in S.grid if S.START <= t < S.END})
    print('days', len(days), 'days with daytime outages', len(S.SCHED_DAYS_WITH_OUTAGES))
