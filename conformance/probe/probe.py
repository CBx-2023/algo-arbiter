# Origin: Codex R10 independent probe (docs/discussion/codex-scratch/r10/), copied verbatim except the
# spec-location and output-location lines. Maintained by Codex. It must NEVER import or read
# spec/schema-v3/ding_m0_ref.py or build_examples.py (ci/check.sh enforces this).
"""Independent v3 review probe. Uses published JSON Schemas, never imports the reference."""
from pathlib import Path
from collections import defaultdict, Counter
import json, hashlib, math
from jsonschema import Draft202012Validator
import os
D=Path(__file__).resolve().parent
V=Path(os.environ.get('LAB_SPEC_DIR',D.parents[1]/'spec'/'schema-v3'))
OUT=Path(os.environ.get('LAB_OUT',D/'out'));OUT.mkdir(parents=True,exist_ok=True)
CASES=V/'examples/cases'
INF=math.inf
def sha(b): return hashlib.sha256(b).hexdigest()
def compact(x): return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode('utf8')
def digest(x): return 'sha256:'+sha(compact(x))
def write(p,x): p.write_text(json.dumps(x,indent=2,ensure_ascii=True)+'\n')
def bad(_): raise ValueError('forbidden token')
def strict(b):
    def integer(s):
        if s=='-0' or abs(int(s))>2**53-1: return bad(s)
        return int(s)
    def pairs(l):
        if len(dict(l))!=len(l): return bad(l)
        return dict(l)
    x=json.loads(b.decode('utf8'),object_pairs_hook=pairs,parse_int=integer,parse_constant=bad,parse_float=bad)
    compact(x)  # refuses lone surrogates in decoded keys and values
    return x
def depth(x):
    if not isinstance(x,(dict,list)):return 0
    return 1+max((depth(v) for v in (x.values() if isinstance(x,dict) else x)),default=0)
validators={f.name.split('-v')[0]:Draft202012Validator(strict(f.read_bytes())) for f in (V/'schemas').glob('*.json')}
def ref(k,i):return dict(kind=k,id=i)
def registration(i,r):
    e=set()
    if not validators['rules'].is_valid(r): e.add('U.profile')
    if not validators['instance'].is_valid(i): return sorted(e|{'I.schema'})
    machines={x['id']:x for x in i['machines']}; ops=[o for j in i['jobs'] for o in j['route']]
    ids=[x['id'] for x in i['machines']+i['jobs']+ops]
    if len(ids)!=len(set(ids)):e.add('I.unique_ids')
    if 'SUPPLY' in ids:e.add('I.reserved_id')
    buf=[x for x in i['machines'] if x['kind']=='buffer']
    if len(buf)!=1:e.add('I.one_buffer')
    if i['robot']['home'] not in [x['id'] for x in buf]:e.add('I.robot_home')
    if len(buf)==1 and len(i['jobs'])>buf[0]['capacity_lots']:e.add('I.initial_buffer')
    order=i['transport']['order']; m=i['transport']['matrix']
    if set(order)!=set(machines) or len(order)!=len(machines):e.add('I.order_bijection')
    if len(m)!=len(order) or any(len(row)!=len(order) for row in m):e.add('I.matrix_shape')
    else:
        if any(m[k][k] for k in range(len(m))):e.add('I.diag_zero')
        if any(v<1 for a,row in enumerate(m) for b,v in enumerate(row) if a!=b):e.add('I.matrix_positive')
    B=0
    for j in i['jobs']:
        for o in j['route']:
            k=machines.get(o['machine'])
            if not k:e.add('I.op_machine_known');continue
            if k['kind']=='buffer' and o['p']!=0:e.add('I.buffer_op_p0')
            if k['kind']!='buffer' and o['p']<1:e.add('I.positive_p')
            if k['kind']=='batch':
                B+=1
                if j['qty']>k['capacity']:e.add('I.qty_fits_batch')
    if 512*(3*len(ops)+4*B)+65536>32*(1<<20):e.add('I.too_large')
    return sorted(e)

def judge(i,r,raw,limit=32<<20):
    reg=registration(i,r)
    if reg:return dict(stage='registration',registration_errors=reg)
    err=[]
    def flag(code,*refs,resource=None,window=None):
        d=dict(code=code,refs=[ref(*x) for x in refs])
        if resource is not None:d['resource']=resource
        if window is not None:d['window']=[None if v==INF else v for v in window]
        err.append(d)
    def result(status,obj=None,match=None):
        return dict(stage='judge',status=status,objective=obj,objective_matches_claim=match,violations_exact=err)
    M={m['id']:m for m in i['machines']}; buf=next(k for k in M if M[k]['kind']=='buffer')
    jobs={j['id']:j for j in i['jobs']}
    ops={}; owner={};prev={};nxt={}
    for j in jobs.values():
        last=None
        for o in j['route']:
            k=o['id'];ops[k]=o;owner[k]=j['id'];prev[k]=last
            if last:nxt[last]=k
            last=k
    L=len(ops);B=sum(M[o['machine']]['kind']=='batch' for o in ops.values())
    if len(raw)>min(limit,65536+512*(3*L+4*B)):
        flag('R.bytes');return result('resource_limit')
    try:s=strict(raw)
    except (ValueError,UnicodeError):flag('S.parse');return result('invalid_format')
    if depth(s)>6:flag('R.depth');return result('resource_limit')
    if not validators['schedule'].is_valid(s):flag('S.schema');return result('invalid_format')
    ts=s['transports'];ps=s['processes'];bs=s['batches'];vs=s['virtual_units']
    if len(ts)>2*L+2*B or len(ps)>L or len(bs)>B or len(vs)>B:
        flag('R.events');return result('resource_limit')
    if (s['instance'],s['rules'])!=(digest(i),digest(r)):flag('S.ref');return result('invalid_format')
    ns=defaultdict(list)
    for typ,ids in [('machine',M),('job',jobs),('op',ops),('transport',[t['id'] for t in ts]),('batch',[b['id'] for b in bs]),('virtual',[v['id'] for v in vs])]:
        for id_ in ids:ns[id_].append(typ)
    for name,types in ns.items():
        if name=='SUPPLY' or len(types)>1:flag('S.dup_id',*((x,name) for x in sorted(types)))
    if err:return result('invalid_format')
    batches={b['id']:b for b in bs};virt={v['id']:v['batch'] for v in vs}
    for t in ts:
        if (t['from'] not in M.keys()|{'SUPPLY'} or t['to'] not in M.keys()|{'SUPPLY'} or t['lot'] not in jobs.keys()|virt.keys()
            or any(t[k] not in ops for k in ('op','after_op') if k in t) or ('batch' in t and t['batch'] not in batches)):
            flag('S.ref',('transport',t['id']))
    for p in ps:
        if p['op'] not in ops or ('batch' in p and p['batch'] not in batches):flag('S.ref',('op',p['op']))
    for b in bs:
        if b['machine'] not in M or set(b['ops'])-ops.keys() or set(b['virtual'])-virt.keys():flag('S.ref',('batch',b['id']))
    for v,b in virt.items():
        if b not in batches:flag('S.ref',('virtual',v))
    if err:return result('invalid_format')
    bylot=defaultdict(list);route=defaultdict(list);un=defaultdict(list);vi=defaultdict(list);vo=defaultdict(list)
    for t in ts:
        tr=('transport',t['id']);j=t['lot'];bylot[j].append(t)
        if t['purpose'] in ('route','unblock'):
            o=t.get('op',t.get('after_op'))
            if owner[o]!=j:flag('S.owner',tr,('op',o))
            (route if t['purpose']=='route' else un)[o].append(t)
        else:
            if virt.get(j)!=t['batch']:flag('S.owner',tr,('batch',t['batch']))
            (vi if t['purpose']=='balance_in' else vo)[j].append(t)
    if err:return result('invalid_format')
    proc=defaultdict(list);member=defaultdict(list)
    for p in ps:proc[p['op']].append(p)
    sequence={o['id']:n for j in jobs.values() for n,o in enumerate(j['route'])}
    for b in bs:
        if M[b['machine']]['kind']!='batch':flag('S.batch_membership',('batch',b['id']))
        seen=set()
        for o in sorted(b['ops'],key=sequence.get):
            member[o].append(b['id'])
            if owner[o] in seen:flag('S.batch_membership',('op',o),('batch',b['id']))
            seen.add(owner[o])
        for v in b['virtual']:
            if virt[v]!=b['id']:flag('S.virtual_membership',('virtual',v),('batch',b['id']))
    for v,b in virt.items():
        if v not in batches[b]['virtual']:flag('S.virtual_membership',('virtual',v),('batch',b))
        if len(vi[v])>1 or len(vo[v])>1:flag('S.balance_multiplicity',('virtual',v))
    for t in ts:
        if t['from']==t['to']:flag('S.self_transport',('transport',t['id']))
        if 'batch' in t:
            endpoints=('SUPPLY',batches[t['batch']]['machine'])
            if t['purpose']=='balance_out':endpoints=endpoints[::-1]
            if endpoints!=(t['from'],t['to']):flag('S.endpoint',('transport',t['id']))
    for o,step in ops.items():
        machine=step['machine'];prior=prev[o];source=ops[prior]['machine'] if prior and not un[prior] else buf
        count=int(source!=machine)
        if count and not route[o]:flag('S.route_missing',('op',o))
        for t in route[o][count:]:flag('S.route_extra',('transport',t['id']),('op',o))
        for t in route[o]:
            if (t['from'],t['to'])!=(source,machine):flag('S.endpoint',('transport',t['id']))
        for n,t in enumerate(un[o]):
            if (t['from'],t['to'])!=(machine,buf):flag('S.endpoint',('transport',t['id']))
            if n or machine==buf or (o in nxt and ops[nxt[o]]['machine']==buf):flag('S.unblock_illegal',('transport',t['id']),('op',o))
        if not proc[o]:flag('S.process_missing',('op',o))
        elif len(proc[o])>1:flag('S.process_duplicate',('op',o))
        if len(member[o])!=int(M[machine]['kind']=='batch'):flag('S.batch_membership',('op',o))
        for b in member[o]:
            if batches[b]['machine']!=machine:flag('S.batch_membership',('op',o),('batch',b))
        for p in proc[o]:
            if ('batch' in p and p['batch'] not in member[o]) or ('batch' not in p and member[o]):flag('S.process_batch',('op',o))
    if err:return result('invalid_format')
    def key(t):return t['start'],t['end'],t['id']
    def transport(t):return ('transport',t['id'])
    def holder(rows,emit):
        old=None
        for row in sorted(rows,key=lambda x:x[:3]):
            if old and row[0]<old[1]:emit(old,row)
            if old is None or row[1]>old[1]:old=row
    holder([(*key(t),) for t in ts],lambda h,c:flag('C3.robot_overlap',('transport',h[2]),('transport',c[2]),resource=i['robot']['id'],window=(c[0],min(h[1],c[1]))))
    order=i['transport']['order'];mat=i['transport']['matrix'];disc=defaultdict(list);batchrows=defaultdict(list)
    for j,visits in bylot.items():
        pos=buf if j in jobs else 'SUPPLY'
        for t in sorted(visits,key=key):
            a,b=t['from'],t['to']
            if pos!=a:flag('C2.path',transport(t))
            pos=b
            d=mat[order.index(buf if a=='SUPPLY' else a)][order.index(buf if b=='SUPPLY' else b)]
            if r['transport_time']=='per_unit_at_batch' and any(M.get(k,{}).get('kind')=='batch' for k in (a,b)):d*=jobs[j]['qty'] if j in jobs else 1
            if t['end']-t['start']!=d:flag('C6.transport_time',transport(t))
    ar={};ar_ref={};leave={};last_op={}
    for j in jobs.values():
        route_ops=j['route']
        for n,step in enumerate(route_ops):
            o=step['id'];prior=prev[o];p=proc[o][0];t=next(iter(route[o]),None)
            before=proc[prior][0]['end'] if prior else 0
            ar[o]=t['end'] if t else before
            ar_ref[o]=[transport(t)] if t else ([('op',prior)] if prior else [])
            if t and prior and t['start']<before:flag('C2.route_order',transport(t),('op',prior))
            if un[o] and un[o][0]['start']<p['end']:flag('C2.unblock',transport(un[o][0]),('op',o))
            if M[step['machine']]['kind']!='batch':
                if p['start']<ar[o]:flag('C7.wait_for_arrival',('op',o),*ar_ref[o])
                if p['end']-p['start']!=step['p']:flag('C8.process_duration',('op',o))
        # Exit of each physically continuous visit, including terminal unloading.
        depart=None; final=None
        for step in reversed(route_ops):
            o=step['id'];k=step['machine'];following=nxt.get(o)
            if un[o] or not following or route[following]:
                depart=un[o][0] if un[o] else (route[following][0] if following and route[following] else None)
                final=o
            leave[o]=depart;last_op[o]=final
            if route[o] and M[k]['kind']=='discrete':
                t=route[o][0]
                disc[k].append((t['start'],depart['end'] if depart else INF,t['id'],transport(depart) if depart else ('op',final)))
    for k,rows in disc.items():holder(rows,lambda h,c:flag('C4.zero_buffer',('transport',c[2]),h[3],resource=k,window=(c[0],h[1])))
    # A valid path has at most one buffered presence per real lot: registered capacity >= jobs.
    for b in bs:
        k=b['machine'];name=b['id'];ops_b=b['ops'];units=b['virtual'];br=('batch',name)
        incoming=[];release=[b['end']]
        for o in ops_b:
            p=proc[o][0]
            if ar[o]>b['start']:flag('C9.batch_sync',br,*ar_ref[o])
            if (p['start'],p['end'])!=(b['start'],b['end']):flag('C9.batch_sync',br,('op',o))
            incoming.extend(route[o])
            after = un[o] or (route[nxt[o]] if o in nxt else [])
            release.append(after[0]['end'] if after else INF)
        for v in units:
            vr=('virtual',v)
            if vi[v]:
                t=vi[v][0];incoming.append(t)
                if t['end']>b['start']:flag('C9.batch_sync',br,transport(t))
            else:flag('V.supply_missing',vr,br)
            if r['batch']['virtual']['unload']=='none':
                if vo[v]:flag('V.unload_forbidden',vr,transport(vo[v][0]))
            elif not vo[v]:
                flag('V.unload_missing',vr,br);release.append(INF)
            else:
                t=vo[v][0];release.append(t['end'])
                if t['start']<b['end']:flag('V.unload_early',vr,transport(t))
        if b['end']-b['start']!=max(ops[o]['p'] for o in ops_b):flag('C10.batch_duration',br)
        qty=sum(jobs[owner[o]]['qty'] for o in ops_b);cap=M[k]['capacity']
        pred=lambda q: q%2==0 if M[k]['layout']=='cross' else q not in (1,cap-1)
        needed=0 if pred(qty) else (1 if qty+1<=cap and pred(qty+1) else None)
        if len(units)!=needed:flag('B.balance',br)
        if qty+len(units)>cap:flag('C13.capacity',br)
        first=min(incoming,key=key) if incoming else None
        batchrows[k].append((first['start'] if first else b['start'],max(release),name,first))
    for k,rows in batchrows.items():
        def conflict(h,c):
            refs=[('batch',h[2]),('batch',c[2])]
            if c[3]:refs.append(transport(c[3])) # third ref undefined for no inbound
            flag('C5.batch_release',*refs,resource=k,window=(c[0],h[1]))
        holder(rows,conflict)
    if err:return result('infeasible')
    obj=max(proc[j['route'][-1]['id']][0]['end'] for j in jobs.values())
    return result('valid',obj,obj==s['claimed_objective'])

def normalized(obj):
    x=dict(obj)
    for k in ('note','schema'):x.pop(k,None)
    if 'violations_exact' in x:x['violations_exact']=sorted(x['violations_exact'],key=compact)
    if 'registration_errors' in x:x['registration_errors']=sorted(x['registration_errors'])
    return x

if __name__=='__main__':
    computed={}
    for f in sorted(CASES.iterdir()):
        computed[f.name]=judge(strict((f/'instance.json').read_bytes()),strict((f/'rules.json').read_bytes()),(f/'schedule.json').read_bytes())
    write(OUT/'computed.json',computed)
    # Comparison pass never passes an expect, case name or result back into judge.
    results={}
    for name,val in computed.items():
        exp=normalized(strict((CASES/name/'expect.json').read_bytes()))
        results[name]={'match':normalized(val)==exp,'computed':val,'expected':exp}
        if not results[name]['match']:print(name,val,exp)
    write(OUT/'comparison.json',results)
    assert len(results)==33 and all(row["match"] for row in results.values()), "judge freeze gate"
    print('exact matches',sum(q['match'] for q in results.values()),'/',len(results))
