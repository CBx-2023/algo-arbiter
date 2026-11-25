"""Independent conformance experiments. Only the optional black-box script calls the supplied APIs."""
import importlib.util,copy,hmac,hashlib
from pathlib import Path
P=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('review',P/'probe.py')
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
A=P/'attacks'; A.mkdir(exist_ok=True)
def get(path):return p.strict(path.read_bytes())
def case(name):
    return [get(p.CASES/name/(k+'.json')) for k in ('instance','rules','schedule')]
def rt(name):return get(p.V/'examples/runtime'/(name+'.json'))
def runid(spec,inst,seed):
    spec_hash=p.digest({k:v for k,v in spec.items() if k!='idempotency_key'})
    return 'r-'+p.sha(p.compact(dict(spec=spec_hash,instance=inst,seed=seed)))[:32]
def canon_schedule(obj):
    obj=copy.deepcopy(obj)
    for k,attrs in [('transports',('start','end','id')),('processes',('start','end','op')),('batches',('start','id')),('virtual_units',('id',))]:
        obj[k].sort(key=lambda x:tuple(x[a] for a in attrs))
    for b in obj['batches']:
        for k in ('ops','virtual'): b[k].sort()
    return p.digest(obj)
def trip(id_,lot,src,dst,st,purpose,op):
    return {'id':id_,'lot':lot,'from':src,'to':dst,'start':st,'end':st+1,'purpose':purpose,
            ('after_op' if purpose=='unblock' else 'op'):op}
def op(id_,machine,d):return dict(id=id_,machine=machine,p=d)
def process(o,a,b,batch=None):
    obj=dict(op=o,start=a,end=b)
    if batch:obj['batch']=batch
    return obj
def batch(id_,o,a,b):return dict(id=id_,machine='M2',ops=[o],start=a,end=b,virtual=[])
def save(name,i,r,s,damage=False):
    s.update(instance=p.digest(i),rules=p.digest(r))
    if damage:s['rules']='sha256:'+'a'*64
    folder=A/name;folder.mkdir(exist_ok=True)
    for key,x in zip(('instance','rules','schedule'),(i,r,s)):p.write(folder/(key+'.json'),x)
    return p.judge(i,r,(folder/'schedule.json').read_bytes())
def test():
    checks={}
    i,r,s=case('g11-none')
    i['jobs'][0]['qty']=2
    s['virtual_units']=[];s['batches']=[batch('B1','J1.1',1,11),batch('B2','J2.1',13,23)]
    s['transports']=[trip('A','J1','M0','M2',0,'route','J1.1'),trip('U','J1','M2','M0',11,'unblock','J1.1'),
                     trip('B','J2','M0','M2',12,'route','J2.1'),trip('C','J1','M0','M1',15,'route','J1.2')]
    s['processes']=[process('J1.1',1,11,'B1'),process('J2.1',13,23,'B2'),process('J1.2',16,18)];s['claimed_objective']=23
    checks['unblock-between-batches']=save('unblock-between-batches',i,r,s)
    # Same transport really is a terminal unblock; completion remains tied to B1.end.
    i['jobs'][0]['route'].pop();s['transports'].pop();s['processes'].pop()
    checks['terminal-unblock-batch']=save('terminal-unblock-batch',i,r,s)
    i,r,s=case('r7-same-tick-unblock-return');s['transports'].reverse()
    checks['same-machine-unblock-shuffled']=save('same-machine-unblock-shuffled',i,r,s)
    i,r,s=case('g11-none');i['jobs']=[dict(id='J1',qty=2,route=[op('O1','M2',2),op('O2','M2',2)])]
    s['virtual_units']=[];s['batches']=[batch('B1','O1',1,3),batch('B2','O2',3,5)]
    s['transports']=[trip('T','J1','M0','M2',0,'route','O1'),trip('U','J1','M2','M0',5,'unblock','O2')]
    s['processes']=[process('O1',1,3,'B1'),process('O2',3,5,'B2')];s['claimed_objective']=5
    checks['batch-no-inbound']=save('batch-no-inbound',i,r,s)
    i,r,s=case('terminal-unblock-needed');i['machines'][0]['capacity_lots']=3
    i['jobs']=[dict(id='J'+j,qty=1,route=[op('O'+j,'M1',1)]) for j in '123']
    s['transports']=[trip('T'+j,'J'+j,'M0','M1',0,'route','O'+j) for j in '321']
    s['processes']=[process('O'+j,1,2) for j in '312'];s['claimed_objective']=2
    checks['triple-holder']=save('triple-holder',i,r,s)
    s['transports'].reverse();checks['triple-holder-permuted']=save('triple-holder-permuted',i,r,s)
    checks['wrong-digest-and-overlaps']=save('wrong-digest-and-overlaps',i,r,s,True)
    # Same spec and different client keys: child identity is invariant, budget change isn't.
    z=rt('runspec');d=z['instances'][0];seed=z['seeds'][0]
    z2=copy.deepcopy(z);z2['budget']['cpu_seconds']=600
    z3=copy.deepcopy(z);z3['idempotency_key']+='-retry'
    checks['run_ids']=[runid(x,d,seed) for x in (z,z2,z3)]
    for k,x in [('budget60',z),('budget600',z2),('retry-key',z3)]:p.write(A/(k+'.json'),x)
    v=rt('verdict-valid');rec=rt('receipt-accepted')
    unsigned=copy.deepcopy(v);sig=unsigned['receipt'].pop('sig')
    checks['demo_hmac_matches']=hmac.compare_digest(sig,hmac.new(b'demo-key-not-secret',p.compact(unsigned),hashlib.sha256).hexdigest())
    checks['valid_bound_to_sample_receipt']=all(v[k]==rec[k] for k in ('run_id','attempt')) and (v['candidate_seq'],v['schedule_raw'])==(rec['seq'],rec['raw_sha256']) and rec['status']=='accepted'
    v.update(candidate_seq=None,schedule_raw=None,schedule_canonical=None)
    z4=copy.deepcopy(z);z4['budget']['counted_phases']=[]
    badid=rt('verdict-valid');badid['run_id']+='\n'
    late=copy.deepcopy(rec);late['received_at_ms']=late['deadline_ms']
    for name,key,x in [('valid-without-submission','verdict',v),('empty-counted-phases','runspec',z4),('newline-id','verdict',badid),('live-at-deadline','candidate-receipt',late)]:
        p.write(A/(name+'.json'),x)
        checks[name]={'schema_valid':p.validators[key].is_valid(x)}
    checks['live-at-deadline']['eligible_by_text']=late['received_at_ms']<late['deadline_ms']
    # Materialize two different event histories with identical visible snapshot fields.
    snap=rt('receipt-deadline-snapshot');deadline=snap['deadline_ms']
    traces=dict(deadline=deadline,freeze_effective=deadline+8,receipt=snap,
                histories=[{'publish':deadline-2,'candidate_complete_at_deadline':True},{'publish':deadline+4,'candidate_complete_at_deadline':False}])
    p.write(A/'delayed-freeze.json',traces)
    p.write(A/'duplicate-at-quota.json',{'max_candidates':1,'min_interval_ms':100,'timeline':[
        {'file':'a.json','finish_ms':10,'raw':'A','accepted_seq':1},
        {'file':'b.json','finish_ms':15,'raw':'A','eligible_statuses':['duplicate','rate_limited','over_quota']},
        {'recovery_rescan':'a.json','raw':'A'}]})
    select=rt('selection');select['selected_seq']=999
    checks['unbound-selected-seq']={'schema_valid':p.validators['selection'].is_valid(select)}
    p.write(A/'unbound-selected-seq.json',select)
    # Valid/registered instance but protocol candidate limit smaller than this actual
    # canonical solution (even the required processing records alone exceed the protocol ceiling).
    ia,ra,sa=case('appendix-a-units'); l=1024
    zz=copy.deepcopy(z);zz['instances']=[p.digest(ia)];zz['rules']=p.digest(ra);zz['protocol']['max_candidate_bytes']=l
    p.write(A/'tiny-protocol-budget.json',zz)
    checks['protocol-length']={'spec_valid':p.validators['runspec'].is_valid(zz),'registration':p.registration(ia,ra),'result':p.judge(ia,ra,p.compact(sa),l)}
    # Independently exercise vectors, incl. the pair with semantically unordered arrays.
    vector_checks={}
    for v in get(p.V/'examples/canon-vectors.json'):
        if 'a_hex' in v:
            a,b=[bytes.fromhex(v[k]) for k in ('a_hex','b_hex')]
            ok=(p.sha(a)==v['a_raw_sha256'].split(':')[-1] and p.sha(b)==v['b_raw_sha256'].split(':')[-1] and
                canon_schedule(p.strict(a))==canon_schedule(p.strict(b))==v['canonical_sha256'])
        else:
            raw=bytes.fromhex(v['input_hex'])
            try:obj=p.strict(raw)
            except ValueError:ok=not v['accept']
            else:ok=v['accept'] and p.sha(raw)==v['raw_sha256'] and p.sha(p.compact(obj))==v['jcs_sha256']
        vector_checks[v['name']]=ok
    checks['canonical_vectors']=vector_checks
    p.write(P/'experiment-results.json',checks)
    for k,v in checks.items():print(k,v if k!='canonical_vectors' else sum(v.values()))
if __name__=='__main__':test()
