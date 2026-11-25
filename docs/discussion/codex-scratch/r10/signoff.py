"""Post-blind replay and sign-off evidence. Reference functions are invoked only as a black box."""
from pathlib import Path
from copy import deepcopy
import hashlib, importlib.util, json, shutil, subprocess, sys, tempfile
D=Path(__file__).resolve().parent
def load(name,path):
    module_spec=importlib.util.spec_from_file_location(name,path)
    obj=importlib.util.module_from_spec(module_spec);module_spec.loader.exec_module(obj);return obj
local=load('independent',D/'protocol.py');p=local.p
ref=load('attachment',p.V/'ding_m0_ref.py')
read=local.read;CH=local.CH
e={};cfg=read(CH/'protocol.json');manifest=read(CH/'manifest.json')
mh=p.digest(manifest);checker=manifest['checker']
rs,cl,issues=local.intake(read(CH/'events.json'),cfg,read(CH/'close-input.json'),manifest['run_id'],manifest['attempt'])
assert not issues
vs={int(f.stem.split('-')[1]):read(f) for f in CH.glob('verdict-*.json')}
e['signatures']={seq:local.signed_check(v) for seq,v in vs.items()}
assert all(e['signatures'].values())
i=read(CH/'instance.json');r=read(CH/'rules.json')
assert (p.digest(i),p.digest(r),p.digest(cfg))==(manifest['instance'],manifest['rules'],manifest['protocol'])
def canonical_schedule(s):
    s=deepcopy(s)
    for key,fields in [('transports',('start','end','id')),('processes',('start','end','op')),('batches',('start','id')),('virtual_units',('id',))]:
        s[key].sort(key=lambda row:tuple(row[f] for f in fields))
    for b in s['batches']:
        b['ops'].sort();b['virtual'].sort()
    return p.digest(s)
files={'sha256:'+p.sha(f.read_bytes()):f for f in (CH/'candidates').glob('*.json')}
e['raw_replay']={}
for receipt in rs:
    if receipt['status']!='accepted':continue
    seq=receipt['seq'];v=vs[seq];f=files[receipt['raw_sha256']];raw=f.read_bytes();s=p.strict(raw)
    got=p.judge(i,r,raw)
    comparisons={'size':len(raw)==receipt['bytes'],'raw':v['schedule_raw']==receipt['raw_sha256'],
        'manifest':v['manifest']==mh,'checker':v['checker']==checker,
        'instance_rules':v['instance']==manifest['instance'] and v['rules']==manifest['rules'],
        'canonical':canonical_schedule(s)==v['schedule_canonical'],'claim':s['claimed_objective']==v['claimed_objective'],
        'verdict':all(got[k]==v[k] for k in ('status','objective','objective_matches_claim')),
        'issues':sorted(got['violations_exact'],key=p.compact)==sorted(({k:x for k,x in z.items() if k!='message'} for z in v['violations']),key=p.compact)}
    assert all(comparisons.values()),comparisons
    e['raw_replay'][seq]={'file':f.name,'checks':comparisons,'objective':got['objective'],'status':got['status']}
def exercise(name,table,rule=cfg['selection'],expected_manifest=mh,expected_checker=checker,fail=False):
    try:
        own=local.select(rs,cl,table,rule,expected_manifest,expected_checker);op=[]
    except local.BindingError as ex:own=None;op=[ex.code]
    val,problems=ref.select(rs,table,rule,cl,manifest=expected_manifest,checker=expected_checker)
    if fail:
        assert own is None and val is None and any(str(x).startswith('S.binding') for x in problems),(val,problems)
    else: assert not problems and own==val
    return {'independent':op,'published':problems,'result':val['selected_seq'] if val else None}
e['best']=exercise('best',vs)
e['last']=exercise('last',vs,'last_valid_before_deadline')
assert (e['best']['result'],e['last']['result'])==(3,5)
e['binding']={}
for name,table,m,k in [('misindexed',{**vs,3:vs[1]},mh,checker),('missing',{n:v for n,v in vs.items() if n!=3},mh,checker),
                       ('extra',{**vs,2:vs[1]},mh,checker),('wrong-manifest',vs,'sha256:'+'a'*64,checker),
                       ('wrong-checker',vs,mh,'sha256:'+'b'*64)]:
    e['binding'][name]=exercise(name,table,expected_manifest=m,expected_checker=k,fail=True)
    p.write(D/'attacks'/(name+'.json'),{'chain':'examples/runtime/chain','expected':'S.binding, no result',
               'verdict_by_seq':{n:f"verdict-{v['candidate_seq']}.json" for n,v in table.items()},'manifest':m,'checker':k})
e['bad_closes']={}
vectors=read(local.E/'protocol-vectors.json'); base=read(CH/'close-input.json')
for name in ('close-tolerance-conflict','inverted-close','premature-deadline-close'):
    vv=next(x for x in vectors if x['name']==name)
    # Apply that anomalous clock/policy to a nonempty scoring cohort; validation at
    # selection is exercised with correctly bound verdicts, including two valid scores.
    events=read(CH/'events.json')
    for capture in events:
        if capture['basis']=='snapshot':capture['captured_at_ms']=vv['close']['confirmed_ms']
    receipts,close,probs=local.intake(events,vv['protocol'],vv['close'],manifest['run_id'],manifest['attempt'])
    other_rs,other,op=ref.intake(manifest['run_id'],manifest['attempt'],events,vv['protocol'],vv['close'])
    assert receipts==other_rs
    assert close==other and [x[0] if isinstance(x,(tuple,list)) else x for x in op]==probs and not close['within_tolerance']
    own=local.select(receipts,close,vs,cfg['selection'],mh,checker);out,err=ref.select(other_rs,vs,cfg['selection'],other,manifest=mh,checker=checker)
    assert not err and own==out and own['selected_seq'] is None and own['outcome']=='infra_failure'
    assert p.validators['selection'].is_valid(own)
    e['bad_closes'][name]={'problems':probs,'within':close['within_tolerance'],'outcome':own['outcome'],'winner':None,'candidate_counts':[len(own['candidates']),len(out['candidates'])]}
# Rebuild in an isolated copy. Hash released JSON artifacts before and after.
with tempfile.TemporaryDirectory(dir=D) as t:
    q=shutil.copytree(p.V,Path(t)/'schema-v3')
    def fingerprints(root):
        return {str(f.relative_to(root)):p.sha(f.read_bytes()) for d in ('schemas','examples') for f in (root/d).rglob('*.json')}
    before=fingerprints(p.V)
    logs=[]
    for name in ('make_schemas.py','build_examples.py','negative_tests.py'):
        proc=subprocess.run([sys.executable,'-IB',str(q/name)],cwd=q,text=True,capture_output=True)
        logs.append(f'{name} exit={proc.returncode}\n'+proc.stdout)
        assert proc.returncode==0, name
    (D/'rebuild.log').write_text('\n'.join(logs))
    after=fingerprints(q);assert before==after
    e['rebuild']={'files':len(before),'byte_identical':True}
# Content identifiers for migration: include the normative text and the full package.
release=[p.V.parent/'d2v3-schema.md']+sorted(f for f in p.V.rglob('*') if f.is_file() and '__pycache__' not in f.parts)
lock={str(f.relative_to(p.V.parent)):p.sha(f.read_bytes()) for f in release}
(D/'freeze-files.sha256').write_bytes(''.join(f'{h}  {name}\n' for name,h in sorted(lock.items())).encode())
e['freeze_manifest_sha256']=p.sha((D/'freeze-files.sha256').read_bytes())
p.write(D/'signoff-results.json',e)
print(json.dumps(e,ensure_ascii=False,indent=1))
