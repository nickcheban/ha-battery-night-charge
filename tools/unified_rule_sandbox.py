"""Unified rule sandbox, 25.10-28.11 (continuous, 1-min battery model from sandbox.py).

Variants
  CUR   production as of 28.11 22:10: V3 (variant B + night part) + night outage need + evening reserve 50 % from 18:00
  U*    unified rule: required = max(A, B)
          A = scheduled outages (backward pass to 23:00 / night part), base = floor 20 %
          B = sudden-blackout reserve: energy for the load from now for D(t) hours
              (D = DAY_H in daytime, until 07:00 capped at EVE_CAP_H from EVE_FROM), ending at B_END %
          SOC < B - 2 with grid -> charge immediately (day AND night); battery is used only above max(A, B)
        U-act: B adds the excess of the actual 30-min load over the profile for the first hour
Snow flag for all variants: panel voltage (both strings < 150 V for 30 min, lux >= 300, 10-14 h; off when both > 250 V),
lux rule as fallback is identical on this period (27.11-28.11 only).
"""
import sys, json, datetime as dt, statistics as st
sys.path.insert(0, '.')
import sandbox as S
import layer as Lm

# ---------- snow flag by voltage (per minute, forward-filled) ----------
def ld(n): return {dt.datetime.strptime(t, '%Y-%m-%d %H:%M'): v for t, v in json.load(open(f'data/{n}.json'))}
v1, v2, lx = ld('pv1v'), ld('pv2v'), ld('lux')
def snow_v():
    flag = False; c_on = c_off = 0; tenmin = {}
    for t in sorted(v1):
        lt = S.loc(t); l = lx.get(t, 0); a = max(v1[t], v2.get(t, 0)); b = min(v1[t], v2.get(t, 0))
        c_on = c_on + 1 if (10 <= lt.hour < 14 and l >= 300 and a < 150) else 0
        c_off = c_off + 1 if (a > 250 and b > 250) else 0
        if not flag and c_on >= 3: flag = True
        if flag and c_off >= 3: flag = False
        tenmin[t] = flag
    out = {}; last = False
    for t in sorted(S.SNOW):
        k = t.replace(minute=(t.minute // 10) * 10)
        if k in tenmin: last = tenmin[k]
        out[t] = last
    return out
S.SNOW = snow_v()
Lm.S.SNOW = S.SNOW

CAP = S.CAP; FL = S.FLOOR / 100 * CAP

def B_need(t, day_h, eve_from, eve_cap_h, b_end, use_actual):
    """kWh needed now to survive a sudden blackout starting now (load x LK, no PV)."""
    lt = S.loc(t)
    morning = dt.datetime.combine(lt.date() + (dt.timedelta(days=1) if lt.hour >= 7 else dt.timedelta(0)), dt.time(7))
    if lt.hour >= eve_from or lt.hour < 7:
        end = min(morning, lt + dt.timedelta(hours=eve_cap_h))
    else:
        end = min(lt + dt.timedelta(hours=day_h), morning)
    e = 0.0; x = lt
    while x < end:
        step = min(dt.timedelta(minutes=30) - dt.timedelta(minutes=x.minute % 30), end - x)
        e += S.PROFILE[x.hour] * S.LK / 1000 * step.total_seconds() / 3600
        x += step
    if use_actual:
        recent = sum(S.load.get(t - dt.timedelta(minutes=m), 500) for m in range(30)) / 30 / 1000
        extra = max(recent - S.PROFILE[lt.hour] * S.LK / 1000, 0) * min(1.0, (end - lt).total_seconds() / 3600)
        e += extra
    return b_end / 100 * CAP + e / S.ETA


Lm.Layer.B = lambda self, t: 0.0


class Unified(Lm.Layer):
    def __init__(self, day_h=4, eve_from=18, eve_cap_h=10, b_end=10, use_actual=False, er=None):
        super().__init__('V3', None)
        self.p = (day_h, eve_from, eve_cap_h, b_end, use_actual); self.er = er

    def B(self, t):
        return B_need(t, *self.p)

    def required(self, t):
        lt = S.loc(t); act = self.active(t)
        base = FL
        start = lt.replace(minute=(lt.minute // 30) * 30, second=0, microsecond=0)
        end = dt.datetime.combine(lt.date(), dt.time(23))
        sl = Lm.slot_list(start, end, lt, self.h)
        end_val = base
        if act:
            tgt = self.night_target(t) / 100 * CAP
            end_val = max(base, Lm.night_need23(lt, tgt, self.h, S.SNOW[t]))
        frac = 1 - (lt.minute % 30) / 30
        h, c = Lm.backward(sl, end_val, end_val, base, S.SNOW[t], frac)
        b = self.B(t)
        h = max(h, b); c = max(c, b)
        return h / CAP * 100, c / CAP * 100


def make_cur(ER, from_h):
    """Production 28.11 22:10: V3 required + evening reserve ER from from_h (copy of evening.make)."""
    def req(self, t):
        lt = S.loc(t); act = self.active(t)
        base = (S.RESERVE if act else S.FLOOR) / 100 * CAP
        start = lt.replace(minute=(lt.minute // 30) * 30, second=0, microsecond=0)
        end = dt.datetime.combine(lt.date(), dt.time(23))
        sl = Lm.slot_list(start, end, lt, self.h)
        end_val = base
        if act:
            tgt = self.night_target(t) / 100 * CAP
            end_val = max(base, Lm.night_need23(lt, tgt, self.h, S.SNOW[t]))
        erk = (ER or 0) / 100 * CAP
        end_val = max(end_val, erk)
        frac = 1 - (lt.minute % 30) / 30
        h, c = Lm.backward(sl, end_val, end_val, base, S.SNOW[t], frac)
        if ER is not None and lt.hour >= from_h: c = max(c, erk)
        return h / CAP * 100, c / CAP * 100
    return req


def simulate(L, night_B=False):
    soc = S.soc_real.get(S.START, 44.0)
    m = S.new_metrics(); mode = 'battery'; rec = 'battery'
    charging_since = None; target = None; last_g = True; last_snow = False
    trace = {}; t = S.START; nightB_chg = 0.0
    while t < S.END:
        lt = S.loc(t); hm = (lt.hour, lt.minute); g_now = S.grid[t] >= 200
        trace[t] = soc
        if hm == (7, 0): m['soc07'].append((lt.date(), soc))
        if hm == (23, 0): m['soc23'].append((lt.date(), soc))
        day = 7 <= lt.hour < 23
        if hm == (23, 5):
            target = L.night_target(t)
            mode = 'charge' if (target - soc) / 100 * CAP > 0.5 and g_now else 'battery'
            charging_since = t if mode == 'charge' else None
        elif (lt.hour >= 23 and hm >= (23, 5)) or (lt.hour < 7 and hm < (6, 58)):
            if lt.minute % 15 == 0 or target is None:
                target = L.night_target(t)
            deficit = (target - soc) / 100 * CAP
            bneed = L.B(t) / CAP * 100 if night_B else 0
            if night_B and g_now and soc < bneed - 2 and mode != 'charge':
                mode = 'charge'; charging_since = t
            elif mode == 'charge' and soc >= max(min(target + 2, 95), bneed):
                mode = 'battery'; charging_since = None
            elif lt.minute % 15 == 0:
                if mode == 'battery' and deficit > 0.7 and g_now:
                    mode = 'charge'; charging_since = t
                elif mode == 'charge' and deficit < 0.3 and soc >= bneed and g_now and charging_since and t - charging_since >= dt.timedelta(minutes=30):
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
    r = S.summarize('', m)
    return r, trace


def autonomy(t0, soc, until_h=None):
    """Sudden blackout at t0: real load, no grid. Lasts until 07:00 (or until_h hours). Returns (ok, hours, soc_end)."""
    lt0 = S.loc(t0)
    if until_h is None:
        end = dt.datetime.combine(lt0.date() + (dt.timedelta(days=1) if lt0.hour >= 7 else dt.timedelta(0)), dt.time(7)) - S.UTC_OFF
    else:
        end = t0 + dt.timedelta(hours=until_h)
    t = t0
    while t < end:
        if t not in S.load: return None
        net = (S.load[t] - S.pv[t]) / 1000
        soc -= max(net, 0) / 60 / S.EFF / CAP * 100 + S.IDLE_W / 1000 / 60 / CAP * 100
        soc += max(-net, 0) / 60 * S.EFF / CAP * 100
        if soc <= 0: return False, (t - t0).total_seconds() / 3600, 0
        t += S.MIN
    return True, (t - t0).total_seconds() / 3600, soc


EVE = [(18, 0), (19, 0), (20, 0), (21, 0), (22, 0), (22, 30), (23, 30), (2, 0)]
DAYT = [(9, 0), (12, 0), (15, 0)]


def survival(trace):
    days = sorted({S.loc(t).date() for t in trace})
    eve = {}; dayt = {}
    for d in days:
        for hh, mm in EVE:
            dd = d + (dt.timedelta(days=1) if hh < 7 else dt.timedelta(0))
            t0 = dt.datetime.combine(dd, dt.time(hh, mm)) - S.UTC_OFF
            if t0 not in trace: continue
            r = autonomy(t0, trace[t0])
            if r is None: continue
            eve.setdefault((hh, mm), []).append(r[0])
        for hh, mm in DAYT:
            t0 = dt.datetime.combine(d, dt.time(hh, mm)) - S.UTC_OFF
            if t0 not in trace: continue
            r = autonomy(t0, trace[t0], until_h=4)
            if r is None: continue
            dayt.setdefault((hh, mm), []).append(r[0])
    return ({f'{h:02d}:{m:02d}': f'{sum(v)}/{len(v)}' for (h, m), v in eve.items()},
            {f'{h:02d}:{m:02d}': f'{sum(v)}/{len(v)}' for (h, m), v in dayt.items()})


if __name__ == '__main__':
    variants = []
    cur = Lm.Layer('V3', None); cur.required = make_cur(50, 18).__get__(cur)
    variants.append(('CUR (ER50 с 18)', cur, False))
    base30 = Lm.Layer('V3', None); base30.required = make_cur(None, 18).__get__(base30)
    variants.append(('V3 без вечернего резерва', base30, False))
    for name, kw, nb in [
        ('U D=4ч/вечер до 07 (≤10ч), конец 10%', dict(day_h=4, eve_cap_h=10, b_end=10), True),
        ('U D=3ч/вечер ≤10ч, конец 5%', dict(day_h=3, eve_cap_h=10, b_end=5), True),
        ('U D=4ч/вечер ≤8ч, конец 10%', dict(day_h=4, eve_cap_h=8, b_end=10), True),
        ('U D=4ч/вечер ≤10ч, конец 10%, +факт', dict(day_h=4, eve_cap_h=10, b_end=10, use_actual=True), True),
        ('U D=4ч, вечер с 20:00 ≤10ч, конец 10%', dict(day_h=4, eve_from=20, eve_cap_h=10, b_end=10), True),
    ]:
        variants.append((name, Unified(**kw), nb))
    out = []
    for name, L, nb in variants:
        r, tr = simulate(L, night_B=nb)
        ev, dy = survival(tr)
        row = dict(name=name, grid_day=r['grid_day'], grid_night=r['grid_night'], chg_day=r['chg_day'], dark_min=r['dark_min'],
                   dark_events=r['dark_events'], soc07_avg=r['soc07_avg'], soc23_avg=r['soc23_avg'], switches_day=r['switches_day'],
                   blackout_to_07=ev, blackout_4h_day=dy)
        out.append(row); print(json.dumps(row, ensure_ascii=False))
    json.dump(out, open('unified_results.json', 'w'), ensure_ascii=False, indent=1)

# ---- extra variants (base 30 %, cap, late schedule) ----
CAP=S.CAP
class U30(U.Unified):
    def __init__(self, cap=None, horizon=None, **kw):
        super().__init__(**kw); self.cap=cap; self.h=horizon
    def B(self, t):
        b=U.B_need(t,*self.p)
        return min(b, self.cap/100*CAP) if self.cap else b
    def required(self, t):
        lt=S.loc(t); act=self.active(t)
        base=(S.RESERVE if act else S.FLOOR)/100*CAP
        start=lt.replace(minute=(lt.minute//30)*30, second=0, microsecond=0)
        end=dt.datetime.combine(lt.date(), dt.time(23))
        sl=Lm.slot_list(start,end,lt,self.h)
        end_val=base
        if act:
            tgt=self.night_target(t)/100*CAP
            end_val=max(base, Lm.night_need23(lt,tgt,self.h,S.SNOW[t]))
        frac=1-(lt.minute%30)/30
        h,c=Lm.backward(sl,end_val,end_val,base,S.SNOW[t],frac)
        b=self.B(t); return max(h,b)/CAP*100, max(c,b)/CAP*100
runs=[('U4/10/10 + база30', U30(day_h=4,eve_cap_h=10,b_end=10), True),
      ('U3 день, вечер с 19 ≤9ч, конец 10%, база30', U30(day_h=3,eve_from=19,eve_cap_h=9,b_end=10), True),
      ('U4/10/10 + база30, потолок 55%', U30(cap=55,day_h=4,eve_cap_h=10,b_end=10), True),
      ('U4/10/10 + база30, график за 60 мин', U30(horizon=60,day_h=4,eve_cap_h=10,b_end=10), True)]
cur=Lm.Layer('V3',60); cur.required=U.make_cur(50,18).__get__(cur)
runs.append(('CUR, график за 60 мин', cur, False))
out=[]
for name,L,nb in runs:
    r,tr=U.simulate(L,night_B=nb); ev,dy=U.survival(tr)
    row=dict(name=name,grid_day=r['grid_day'],grid_night=r['grid_night'],chg_day=r['chg_day'],dark_min=r['dark_min'],dark_events=r['dark_events'],soc07_avg=r['soc07_avg'],soc23_avg=r['soc23_avg'],switches_day=r['switches_day'],blackout_to_07=ev,blackout_4h_day=dy)
    out.append(row); print(json.dumps(row,ensure_ascii=False),flush=True)
json.dump(out,open('unified2_results.json','w'),ensure_ascii=False,indent=1)
