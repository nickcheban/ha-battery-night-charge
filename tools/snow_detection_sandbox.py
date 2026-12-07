import json, datetime as dt, statistics as st, sys
sys.path.insert(0,'.')
import sandbox as S
def ld(n): return {dt.datetime.strptime(t,'%Y-%m-%d %H:%M'):v for t,v in json.load(open(f'data/{n}.json'))}
v1=ld('pv1v'); v2=ld('pv2v'); lx=ld('lux')
def pv10(t): return st.mean(S.pv.get(t+dt.timedelta(minutes=m),0) for m in range(10))
ts=sorted(v1)
def run(rule, on_n=3, off_n=3):
    flag=False; c_on=c_off=0; out={}
    for t in ts:
        lt=S.loc(t); l=lx.get(t,0); a=max(v1[t],v2.get(t,0)); b=min(v1[t],v2.get(t,0))
        if rule=='V':
            on_c = 10<=lt.hour<14 and l>=300 and a<150
            off_c = a>250 and b>250
        else:
            p=pv10(t); r=p/l if 200<=l<=3000 else None
            on_c = r is not None and r<0.1 and (dt.time(9,30)<=lt.time()<=dt.time(14,30))
            off_c = r is not None and r>0.3
        c_on = c_on+1 if on_c else 0; c_off = c_off+1 if off_c else 0
        if not flag and c_on>=on_n: flag=True
        if flag and c_off>=off_n: flag=False
        out[t]=flag
    return out
res={}
for name in ['V','L']:
    f=run(name); res[name]=f
    days=sorted({S.loc(t).date() for t,v in f.items() if v})
    first=min((t for t,v in f.items() if v and S.loc(t).date()>=dt.date(2026,11,27)), default=None)
    print(name,'days flagged:',[d.strftime('%d.%m') for d in days],' first on 27.11+:',S.loc(first).strftime('%d.%m %H:%M') if first else None)
fdays=sorted({S.loc(t).date() for t,v in S.SNOW.items() if v})
print('F (forecast rule) days flagged:',[d.strftime('%d.%m') for d in fdays])
print('27.11 timeline (local): time V1 V2 lux')
for t in ts:
    lt=S.loc(t)
    if lt.date()==dt.date(2026,11,27) and 8<=lt.hour<=15 and lt.minute%30==0:
        print(lt.strftime('%H:%M'),round(v1[t]),round(v2[t]),round(lx.get(t,0)))
json.dump({k:[S.loc(t).strftime('%Y-%m-%d %H:%M') for t,v in f.items() if v] for k,f in res.items()},open('snow_rules_flags.json','w'))
