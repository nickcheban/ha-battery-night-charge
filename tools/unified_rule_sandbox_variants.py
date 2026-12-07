import sys, json, datetime as dt
sys.path.insert(0,'.')
import unified_rule_sandbox as U, sandbox as S, layer as Lm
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
