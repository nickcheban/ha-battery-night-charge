"""Evening reserve sandbox (v4.2.2): sudden blackout until 07:00 vs evening reserve 30/40/50/60 %.
Runs on top of protection_layer_sandbox.py (import name: layer) and day_regulator_sandbox_continuous.py (import name: sandbox)."""
import sys, datetime as dt, json, statistics as st
sys.path.insert(0,'.')
import sandbox as S, layer as Lm
orig_required = Lm.Layer.required
def make(ER, from_h):
    def req(self, t):
        lt = S.loc(t)
        act = self.active(t)
        base = (S.RESERVE if act else S.FLOOR) / 100 * S.CAP
        start = lt.replace(minute=(lt.minute // 30) * 30, second=0, microsecond=0)
        end = dt.datetime.combine(lt.date(), dt.time(23))
        sl = Lm.slot_list(start, end, lt, self.h)
        end_val = base
        if act:
            tgt = self.night_target(t) / 100 * S.CAP
            end_val = max(base, Lm.night_need23(lt, tgt, self.h, S.SNOW[t]))
        if ER is not None:
            end_val = max(end_val, ER / 100 * S.CAP)
            if lt.hour >= from_h: base = max(base, ER / 100 * S.CAP)
        frac = 1 - (lt.minute % 30) / 30
        h, c = Lm.backward(sl, end_val, end_val, base, S.SNOW[t], frac)
        return h / S.CAP * 100, c / S.CAP * 100
    return req
def autonomy(t0, soc):
    t = t0; lt0 = S.loc(t0)
    end = dt.datetime.combine(lt0.date() + dt.timedelta(days=1), dt.time(7)) - S.UTC_OFF
    while t < end:
        net = (S.load[t] - S.pv[t]) / 1000
        soc -= max(net, 0) / 60 / S.EFF / S.CAP * 100 + S.IDLE_W / 1000 / 60 / S.CAP * 100
        if soc <= 0: return (t - t0).total_seconds() / 3600, False, 0
        t += S.MIN
    return (t - t0).total_seconds() / 3600, True, soc
rows = []
for ER, fh in [(None, 18), (40, 18), (50, 18), (60, 18)]:
    trace = {}
    ostep = S.step
    def step(soc, mode, t, m, **kw):
        trace[t] = soc; return ostep(soc, mode, t, m, **kw)
    S.step = step
    Lm.Layer.required = make(ER, fh)
    r = Lm.simulate('V3')
    S.step = ostep
    surv = []; hrs = []; fin = []
    for d in sorted({S.loc(t).date() for t in trace}):
        for hh, mm in [(18,0),(19,0),(20,0),(21,0),(22,0),(22,30)]:
            t0 = dt.datetime.combine(d, dt.time(hh, mm)) - S.UTC_OFF
            if t0 not in trace or t0 + dt.timedelta(hours=9) > S.END + dt.timedelta(days=1): continue
            h, ok, s = autonomy(t0, trace[t0]); surv.append(ok); hrs.append(h); fin.append(s)
    s18 = [trace[dt.datetime.combine(d, dt.time(18)) - S.UTC_OFF] for d in sorted({S.loc(t).date() for t in trace}) if dt.datetime.combine(d, dt.time(18)) - S.UTC_OFF in trace]
    rows.append(dict(ER=ER or '30 (сейчас)', grid_day=r['grid_day'], grid_night=r['grid_night'], dark_min=r['dark_min'],
        survive_pct=round(100*sum(surv)/len(surv)), n=len(surv), auton_h_median=round(st.median(hrs),1), auton_h_p10=round(sorted(hrs)[len(hrs)//10],1),
        soc18_avg=round(st.mean(s18),1), soc07_avg=r['soc07_avg']))
    print(rows[-1])
json.dump(rows, open('evening_results.json','w'), ensure_ascii=False, indent=1)
