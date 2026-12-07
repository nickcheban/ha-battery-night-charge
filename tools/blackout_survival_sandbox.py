"""Blackout-survival sandbox (30.11): blackout reserve along the whole horizon.

Criterion: a sudden blackout starting at any hour (until 07:00, at most 12 h) must not
switch the house off (battery stays > 5 %), with the real load and with a reduced load
(hourly median = no kettle/oven/microwave spikes). Tariff cost is NOT a criterion.

Variants
  NOW-55      production 29.11: required = max(schedule pass, B(now)), B capped 55 %
  FWD-xx      B is a floor at the start of every grid slot along the horizon until next 07:00
              (so the battery must hold B(t_end) when each scheduled outage ends), cap xx;
              night regulator charges when SOC < required - 2 (grid present), any tariff
  *-early     planner sees every outage starting 30 min later than it really does
"""
import sys, json, datetime as dt, statistics as st, collections, functools
sys.path.insert(0, '.')
import sandbox as S
import layer as Lm
import unified_rule_sandbox as U   # sets S.SNOW from panel voltage, B_need, autonomy helpers

CAP = S.CAP; FL = S.FLOOR / 100 * CAP
REAL_LAST = max(dt.datetime.strptime(t, '%Y-%m-%d %H:%M') for t, _ in json.load(open('data/load.json')))

# reduced load: hourly median over the period
_by = collections.defaultdict(list)
for t, v in S.load.items():
    if S.START <= t < S.END: _by[S.loc(t).hour].append(v)
SHED = {h: sorted(v)[len(v) // 2] for h, v in _by.items()}

PLAN_REAL = dict(S.SCHED)
def early(s):  # remove the first slot of every outage run -> planner thinks it starts 30 min later
    out = list(s)
    for i, ch in enumerate(s):
        if ch == '0' and (i == 0 or s[i - 1] != '0'): out[i] = '1'
    return ''.join(out)
PLAN_EARLY = {d: early(s) for d, s in S.SCHED.items()}


@functools.lru_cache(maxsize=None)
def B_at(t_local, cap):
    """Blackout reserve (kWh) for local time t_local (start of slot)."""
    t_utc = t_local - S.UTC_OFF
    b = U.B_need(t_utc, 4, 18, 10, 10, False)
    return min(max(b, FL), cap / 100 * CAP)


class Fwd(Lm.Layer):
    def __init__(self, cap, forward=True):
        super().__init__('V3', None); self.cap = cap; self.fwd = forward

    def B(self, t):
        lt = S.loc(t).replace(second=0, microsecond=0)
        return B_at(lt, self.cap)

    def required(self, t):
        lt = S.loc(t); act = self.active(t)
        base = (S.RESERVE if act else S.FLOOR) / 100 * CAP
        start = lt.replace(minute=(lt.minute // 30) * 30, second=0, microsecond=0)
        if not self.fwd:
            # production 29.11: schedule pass to 23:00 (+ night need) and B only now
            end = dt.datetime.combine(lt.date(), dt.time(23))
            sl = Lm.slot_list(start, end, lt, self.h)
            end_val = base
            if act:
                tgt = self.night_target(t) / 100 * CAP
                end_val = max(base, Lm.night_need23(lt, tgt, self.h, S.SNOW[t]))
            h, c = Lm.backward(sl, end_val, end_val, base, S.SNOW[t], 1 - (lt.minute % 30) / 30)
            b = self.B(t)
            return max(h, b) / CAP * 100, max(c, b) / CAP * 100
        # forward: slots from now to next 07:00, B floor at every grid slot start
        morning = dt.datetime.combine(lt.date() + (dt.timedelta(days=1) if lt.hour >= 7 else dt.timedelta(0)), dt.time(7))
        sl = Lm.slot_list(start, morning, lt, self.h)
        k = 0 if S.SNOW[t] else S.K
        h = c = max(base, B_at(morning, self.cap))
        for i in range(len(sl) - 1, -1, -1):
            st_, off = sl[i]
            load_kw = S.PROFILE[st_.hour] * S.LK / 1000
            pv_kw = S.fc_hour.get(st_.replace(minute=0), 0) / 1000 * k
            dth = 0.5 * ((1 - (lt.minute % 30) / 30) if i == 0 else 1)
            if off:
                net = (load_kw - pv_kw) * dth
                if net > 0: h += net / S.ETA; c += net / S.ETA
                else: h = max(base, h + net * S.ETA); c = max(FL, c + net * S.ETA)
            else:
                c = max(FL, c - max(S.GRID_KW - load_kw, 0) * S.ETA * dth)
                bf = B_at(st_ if i else lt.replace(second=0, microsecond=0), self.cap)
                h = max(h, bf); c = max(c, bf)
        b = self.B(t)
        return max(h, b) / CAP * 100, max(c, b) / CAP * 100


def simulate(L):
    soc = S.soc_real.get(S.START, 44.0)
    m = S.new_metrics(); mode = 'battery'; rec = 'battery'
    charging_since = None; target = None; last_g = True; last_snow = False
    trace = {}; t = S.START
    while t < S.END:
        lt = S.loc(t); hm = (lt.hour, lt.minute); g_now = S.grid[t] >= 200
        trace[t] = soc
        if hm == (7, 0): m['soc07'].append((lt.date(), soc))
        if hm == (23, 0): m['soc23'].append((lt.date(), soc))
        day = 7 <= lt.hour < 23
        if hm == (23, 5):
            target = max(L.night_target(t), L.B(t) / CAP * 100)
            mode = 'charge' if (target - soc) / 100 * CAP > 0.5 and g_now else 'battery'
            charging_since = t if mode == 'charge' else None
        elif (lt.hour >= 23 and hm >= (23, 5)) or (lt.hour < 7 and hm < (6, 58)):
            if lt.minute % 15 == 0 or target is None:
                target = max(L.night_target(t), L.B(t) / CAP * 100)
            need_h = need_c = 0
            if L.fwd and lt.minute % 5 == 0:
                need_h, need_c = L.required(t)
                L._nh = need_h
            need_h = getattr(L, '_nh', 0) if L.fwd else 0
            deficit = (target - soc) / 100 * CAP
            if L.fwd and g_now and lt.minute % 5 == 0 and soc < need_c - 2 and mode != 'charge':
                mode = 'charge'; charging_since = t
            elif mode == 'charge' and soc >= max(min(target + 2, 95), need_h):
                mode = 'battery'; charging_since = None
            elif lt.minute % 15 == 0:
                if mode == 'battery' and deficit > 0.7 and g_now:
                    mode = 'charge'; charging_since = t
                elif mode == 'charge' and deficit < 0.3 and soc >= need_h and g_now and charging_since and t - charging_since >= dt.timedelta(minutes=30):
                    mode = 'battery'; charging_since = None
        elif hm == (6, 58):
            mode = 'battery'; rec = 'battery'
        if day:
            event = (g_now and not last_g) or (S.SNOW[t] != last_snow)
            mod = lt.hour * 60 + lt.minute
            if g_now and (mod % 5 == 0 or event):
                h, c = L.required(t)
                new = S.recommend(rec if rec != 'no_grid' else mode, soc, h, c)
                rec = new
                if new != mode:
                    mode = new; m['switches_day'] += 1
        last_g, last_snow = g_now, S.SNOW[t]
        soc, _ = S.step(soc, mode, t, m)
        t += S.MIN
    return S.summarize('', m), trace


def survive(t0, soc, shed):
    lt0 = S.loc(t0)
    morning = dt.datetime.combine(lt0.date() + (dt.timedelta(days=1) if lt0.hour >= 7 else dt.timedelta(0)), dt.time(7)) - S.UTC_OFF
    end = min(morning, t0 + dt.timedelta(hours=12))
    if end > REAL_LAST: return None
    t = t0; mn = soc
    while t < end:
        L = (SHED[S.loc(t).hour] if shed else S.load[t]) / 1000
        net = L - S.pv[t] / 1000
        if net > 0: soc -= net / 60 / S.EFF / CAP * 100
        else: soc += -net / 60 * S.EFF / CAP * 100
        soc -= S.IDLE_W / 1000 / 60 / CAP * 100
        mn = min(mn, soc)
        if soc <= 5: return False, mn
        t += S.MIN
    return True, mn


def survival(trace):
    res = {}
    for shed in (False, True):
        by_h = collections.defaultdict(list); worst = []
        for t0 in trace:
            if t0.minute != 0: continue
            r = survive(t0, trace[t0], shed)
            if r is None: continue
            by_h[S.loc(t0).hour].append(r[0])
            if not r[0]: worst.append(S.loc(t0).strftime('%d.%m %H:00'))
        tot = sum(sum(v) for v in by_h.values()); n = sum(len(v) for v in by_h.values())
        res['shed' if shed else 'real'] = dict(pct=round(100 * tot / n, 1), fails=n - tot, n=n,
            by_hour={h: f'{sum(v)}/{len(v)}' for h, v in sorted(by_h.items())}, fail_list=worst)
    return res


if __name__ == '__main__':
    variants = [('NOW-55', 55, False, PLAN_REAL)]
    for cap in (55, 70, 85, 100):
        variants.append((f'FWD-{cap}', cap, True, PLAN_REAL))
    variants += [('NOW-55-early', 55, False, PLAN_EARLY), ('FWD-70-early', 70, True, PLAN_EARLY), ('FWD-85-early', 85, True, PLAN_EARLY)]
    out = []
    for name, cap, fwd, plan in variants:
        S.SCHED = plan; Lm.S.SCHED = plan
        L = Fwd(cap, fwd)
        r, tr = simulate(L)
        S.SCHED = PLAN_REAL; Lm.S.SCHED = PLAN_REAL
        sv = survival(tr)
        s3011 = {S.loc(t).strftime('%H:%M'): round(v, 1) for t, v in tr.items() if S.loc(t).date() == dt.date(2026, 11, 30) and S.loc(t).minute == 0 and 12 <= S.loc(t).hour <= 19}
        row = dict(name=name, grid_day=r['grid_day'], grid_night=r['grid_night'], dark_min=r['dark_min'], dark_events=r['dark_events'],
                   soc07=r['soc07_avg'], soc23=r['soc23_avg'], switches=r['switches_day'], real=sv['real'], shed=sv['shed'], d3011=s3011)
        out.append(row)
        print(name, '| dark', r['dark_min'], '| real', sv['real']['pct'], f"({sv['real']['fails']}/{sv['real']['n']})", '| shed', sv['shed']['pct'], f"({sv['shed']['fails']} fails)", '| day/night', r['grid_day'], r['grid_night'], '| 30.11', s3011, flush=True)
    json.dump(out, open('blackout2_results.json', 'w'), ensure_ascii=False, indent=1, default=str)
