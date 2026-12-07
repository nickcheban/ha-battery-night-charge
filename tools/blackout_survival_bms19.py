"""Same as blackout2/3 but 'house passed' = battery never below 19 % (BMS limit), and the
blackout reserve must leave 20-25 % at the end instead of 10 %."""
import sys, json, functools, datetime as dt
sys.path.insert(0,'.')
import blackout_survival_sandbox as B2, sandbox as S, unified_rule_sandbox as U
LIMIT = 19.0
def survive(t0, soc, shed):
    lt0 = S.loc(t0)
    morning = dt.datetime.combine(lt0.date() + (dt.timedelta(days=1) if lt0.hour >= 7 else dt.timedelta(0)), dt.time(7)) - S.UTC_OFF
    end = min(morning, t0 + dt.timedelta(hours=12))
    if end > B2.REAL_LAST: return None
    t = t0; mn = soc
    while t < end:
        L = (B2.SHED[S.loc(t).hour] if shed else S.load[t]) / 1000
        net = L - S.pv[t] / 1000
        soc += (-net / 60 / S.EFF if net > 0 else -net / 60 * S.EFF) / B2.CAP * 100
        soc -= S.IDLE_W / 1000 / 60 / B2.CAP * 100
        mn = min(mn, soc)
        if soc < LIMIT: return False, mn
        t += S.MIN
    return True, mn
B2.survive = survive
out=[]
runs=[('Сейчас: B «на сейчас», потолок 55, конец 10%', None, 4, 10, 55, False),
      ('По горизонту, день 4ч, конец 20%, без потолка', None, 4, 20, 100, True),
      ('По горизонту, день 8ч, конец 20%, без потолка', None, 8, 20, 100, True),
      ('По горизонту, день 12ч, конец 20%, без потолка', None, 12, 20, 100, True),
      ('По горизонту, день 8ч, конец 25%, без потолка', None, 8, 25, 100, True),
      ('По горизонту, день 12ч, конец 25%, без потолка', None, 12, 25, 100, True)]
for name,_,day_h,b_end,cap,fwd in runs:
    eve_cap = 10 if day_h == 4 else 12
    @functools.lru_cache(maxsize=None)
    def B_at(t_local, cap, _d=day_h, _e=b_end, _c=eve_cap):
        b = U.B_need(t_local - S.UTC_OFF, _d, 18, _c, _e, False)
        return min(max(b, B2.FL), cap / 100 * B2.CAP)
    B2.B_at = B_at
    L = B2.Fwd(cap, fwd)
    r, tr = B2.simulate(L); sv = B2.survival(tr)
    out.append(dict(name=name, grid_day=r['grid_day'], grid_night=r['grid_night'], dark_min=r['dark_min'], soc07=r['soc07_avg'], soc23=r['soc23_avg'], switches=r['switches_day'], real=sv['real'], shed=sv['shed']))
    print(name,'| dark',r['dark_min'],'| real',sv['real']['pct'],f"({sv['real']['fails']}/{sv['real']['n']})",'| shed',sv['shed']['pct'],f"({sv['shed']['fails']})",'| grid',round(r['grid_day']+r['grid_night']),'| shed by h',sv['shed']['by_hour'],flush=True)
json.dump(out,open('blackout4_results.json','w'),ensure_ascii=False,indent=1,default=str)
