"""Additional contract inputs. Reference functions below are called as a black box AFTER blind replay."""
from pathlib import Path
import importlib.util,copy,itertools,hmac,hashlib
D=Path(__file__).resolve().parent
def module(name,f):
    s=importlib.util.spec_from_file_location(name,f);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
local=module('localproto',D/'protocol.py');p=local.p
ref=module('published',p.V/'ding_m0_ref.py')
V=ref.load_validators(p.V/'schemas')
A=D/'attacks';read=local.read;copyof=copy.deepcopy;report={}
policy=read(local.E/'runtime/runspec.json')['protocol']
def data(name):
    q=p.CASES/name
    return tuple(read(q/(k+'.json')) for k in ('instance','rules','schedule'))
def physical(name,i,r,s):
    q=A/name;q.mkdir(exist_ok=True)
    s.update(instance=p.digest(i),rules=p.digest(r))
    for k,o in [('instance',i),('rules',r),('schedule',s)]:p.write(q/(k+'.json'),o)
    raw=p.compact(s);ours=p.judge(i,r,raw);theirs=ref.judge(i,r,raw,V)
    remove=lambda v:{k:x for k,x in v.items() if k!='message'}
    equiv=(ours['status']==theirs['status'] and ours['objective']==theirs['objective'] and
           sorted(ours['violations_exact'],key=p.compact)==sorted(map(remove,theirs['violations']),key=p.compact))
    report[name]={'independent':ours,'published':theirs,'match':equiv}
i,r,s=data('r8-unblock-between-batches')
u=next(x for x in s['transports'] if x['purpose']=='unblock');u.update(start=9,end=10)
physical('early-unload',i,r,s)
i,r,s=data('same-job-twice-in-batch')
for b in s['batches']:b['ops'].reverse()
physical('membership-order-reversed',i,r,s)
# Three batches on one physical machine. Middle one never unloads, third must conflict.
i,r,s=data('r8-unblock-between-batches')
i['machines'][0]['capacity_lots']=3
i['jobs'].append(dict(id='J3',qty=2,route=[dict(id='J3.1',machine='M2',p=10)]))
s['transports'].append({'id':'TNew','purpose':'route','op':'J3.1','lot':'J3','from':'M0','to':'M2','start':23,'end':24})
s['batches'].append(dict(id='B3',machine='M2',ops=['J3.1'],virtual=[],start=24,end=34))
s['processes'].append(dict(op='J3.1',batch='B3',start=24,end=34))
s['claimed_objective']=34
physical('three-batch-holder',i,r,s)

vectors=read(local.E/'protocol-vectors.json');base=next(v for v in vectors if v['name']=='duplicate-at-quota')
def protocol_case(name,events,policy,close,manual=None):
    body={'events':events,'protocol':policy,'close':close}
    if manual is not None: body['hand_expect']=manual
    p.write(A/(name+'.json'),body)
    a,c,err=local.intake(events,policy,close)
    ra,rc,re=ref.intake('test',1,events,policy,close)
    rows=[[x['seq'],x['file'],x['status'],x['duplicate_of_seq']] for x in a]
    report[name]=dict(rows=rows,issues=err,within=c['within_tolerance'],reference_issues=re,
                      reference_within=rc['within_tolerance'],equal=(a==ra and c==rc and err==re))
    if manual is not None:assert rows==manual and c['rejections_total']==3 and c['rejections_recorded']==2
    return a,c
# Proposed tenth published vector. Equal live timestamps, reversed input, duplicate beats
# rate and quota; suppressed excess rejection must still count, without using a receipt seq.
pol={**policy,'max_candidates':1,'max_rejections':2,'min_interval_ms':100}
close=base['close'];t=close['requested_ms']-1000
def ev(cid,raw,basis='live_capture'):
    return dict(capture_id=cid,basis=basis,file=cid+'.json',captured_at_ms=t if basis=='live_capture' else close['confirmed_ms'],
                complete=True,bytes=1,bytes_read=1,raw_sha256=p.digest(raw))
aa=ev('a','first');bb=ev('b','first');cc=ev('c','third');zz=ev('z','first','snapshot')
protocol_case('proposed-10-equal-time',[cc,bb,aa,zz,copyof(bb)],pol,close,
              [[1,'a.json','accepted',None],[2,'b.json','duplicate',1],[3,'c.json','rate_limited',None]])
protocol_case('same-capture-id-different-content',[aa,{**aa,'raw_sha256':p.digest('changed')}],pol,close)
outside=next(v for v in vectors if v['name']=='delayed-freeze-out-of-tolerance')
protocol_case('close-tolerance-conflict',outside['events'],outside['protocol'],{**outside['close'],'tolerance_ms':1000})
# Out-of-order causal times are not a trustworthy close, regardless of F-D <= tolerance.
protocol_case('inverted-close',[],policy,{**close,'confirmed_ms':close['requested_ms']-1})

rs=[read(local.CH/f'receipt-{k}.json') for k in range(1,6)];cl=read(local.CH/'attempt-close.json')
vs={n:read(local.CH/f'verdict-{n}.json') for n in (1,3,5)}
for rule in ('best_valid_before_deadline','last_valid_before_deadline'):
    x=local.select(rs,cl,list(vs.values()),rule);y=ref.select(rs,vs,rule,cl)
    report[rule]={'chosen':x['selected_seq'],'equal':x==y}
p.write(A/'tie-best-last.json',{'receipts':[r['seq'] for r in rs],'verdicts':{n:v['objective'] for n,v in vs.items()},'expected_best':3,'expected_last':5})
sel=read(local.CH/'selection.json');tampered={**sel,'selected_seq':999}
report['selection999']=dict(independent_reject=sel!=tampered,reference_problems=ref.check_selection(tampered,rs,vs,cl))
wrong={**vs,3:vs[1]}
p.write(A/'misindexed-signed-verdict.json',{'chain':'runtime/chain','given_by_seq':{1:'verdict-1.json',3:'verdict-1.json',5:'verdict-5.json'},'expected':'reject input binding before selection'})
ref_sel=ref.select(rs,wrong,sel['rule'],cl)
try:local.select(rs,cl,list(wrong.values()),sel['rule']);rejected=False
except ValueError:rejected=True
report['misindexed-signed-verdict']=dict(independent_reject=rejected,reference_selected=ref_sel['selected_seq'],
                                        reference_check=ref.check_selection(ref_sel,rs,wrong,cl))
v=copyof(vs[3]);v.update(candidate_seq=None,schedule_raw=None,schedule_canonical=None)
report['absent-candidate-valid-schema-rejected']=not p.validators['verdict'].is_valid(v)
def derive(s,id_,seed):
    full=p.digest({'spec':p.digest({k:v for k,v in s.items() if k!='idempotency_key'}),'instance':id_,'seed':seed})
    return 'r-'+full[7:39],full
spec=read(local.E/'runtime/runspec.json')
instances={p.digest(i):i for i in (read(f) for f in p.CASES.glob('*/instance.json'))}
def admit(ledger,s):
    keys,children=ledger;d=p.digest({k:v for k,v in s.items() if k!='idempotency_key'});k=s['idempotency_key']
    if k in keys and keys[k]!=d:return 'P.idempotency_conflict'
    pending={}
    for id_ in s['instances']:
        if id_ not in instances:return 'P.instance_unregistered'
        i=instances[id_];batch={m['id'] for m in i['machines'] if m['kind']=='batch'}
        ops=[o for j in i['jobs'] for o in j['route']]
        if s['protocol']['max_candidate_bytes']<65536+512*(3*len(ops)+4*sum(o['machine'] in batch for o in ops)):return 'P.protocol_bytes'
        for seed in s['seeds']:
            short,full=derive(s,id_,seed)
            if short in children and children[short]!=full:return 'P.run_id_collision'
            pending[short]=full
    res='reuse' if all(k in children for k in pending) else 'new'
    keys[k]=d;children.update(pending);return res
baseid=spec['instances'][0];seed=spec['seeds'][0]
larger=copyof(spec);larger['budget']['cpu_seconds']=600
renamed={**spec,'idempotency_key':'another-science-key'}
ledger=({},{});seq=[admit(ledger,s) for s in (spec,renamed,larger)]
injected=({}, {derive(spec,baseid,spec['seeds'][-1])[0]:'sha256:'+'f'*64});before=copyof(injected)
coll=admit(injected,spec)
tiny=copyof(spec);tiny['protocol']['max_candidate_bytes']=1024
unknown=copyof(spec);unknown['instances'].append('sha256:'+'e'*64)
report['admission']=dict(ids=[derive(s,baseid,seed)[0] for s in (spec,larger,renamed)],
                        statuses=seq,reused_children=len(ledger[1]),collision=coll,atomic=injected==before,
                        incompatible=admit(({},{}),tiny),unknown=admit(({},{}),unknown))
p.write(A/'admission-second-child-conflict.json',{'runspec':spec,'preexisting':injected[1],'expected':'refuse entire parent; no prior seed newly created'})
# Compare original candidate bytes, where published independently among the 33 cases.
by_raw={p.sha(f.read_bytes()):f for f in p.CASES.glob('*/schedule.json')}
report['chain_verdict_inputs']={}
for n,v in vs.items():
    path=by_raw.get(v['schedule_raw'][7:])
    item={'signature':local.signed_check(v),'raw_fixture':path.parent.name if path else None}
    if path:
        x=p.judge(read(path.parent/'instance.json'),read(path.parent/'rules.json'),path.read_bytes())
        item['verdict_semantics_match']=(x['status'],x['objective'],x['objective_matches_claim'])==(v['status'],v['objective'],v['objective_matches_claim'])
    report['chain_verdict_inputs'][n]=item
# Exercise late-child collision in the published in-memory admission attachment.
refledger={'keys':{},'runs':copyof(injected[1])}
saved=copyof(refledger)
result=ref.admit(refledger,spec,instances)
p.write(D/'reference-admission.json',dict(result=result,before=saved,after=refledger))
report['reference_admission_collision']={'errors':result['errors'],'new':result['new'],'atomic':saved==refledger}

# A terminal discrete departure that starts during processing and overlaps the next inbound.
i,r,s=data('terminal-unblock-needed')
for t in s['transports']:
    if t['purpose']=='unblock':t.update(start=2,end=3)
    if t.get('op')=='J2.1':t.update(start=2,end=3)
physical('discrete-early-release-overlap',i,r,s)
p.write(D/'audit-results.json',report)
for k,v in report.items():print(k,v if 'published' not in str(v) else (v['independent'],v['match']))
