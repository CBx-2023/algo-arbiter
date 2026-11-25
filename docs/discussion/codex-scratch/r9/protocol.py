"""Offline independent replay of v3.1 §7–9. Never imports the reference or builder."""
from pathlib import Path
from copy import deepcopy
import hashlib,hmac,importlib.util
D=Path(__file__).resolve().parent
sp=importlib.util.spec_from_file_location('review_probe',D/'probe.py')
p=importlib.util.module_from_spec(sp);sp.loader.exec_module(p)
E=p.V/'examples'; CH=E/'runtime/chain'
def read(f):return p.strict(f.read_bytes())

def intake(events,policy,trigger,run='test',attempt=1):
    D0,Q,F=(trigger[x] for x in ('deadline_ms','requested_ms','confirmed_ms'))
    live=sorted((x for x in events if x['basis']=='live_capture'),key=lambda x:(x['captured_at_ms'],x['capture_id']))
    snapshots=sorted((x for x in events if x['basis']=='snapshot'),key=lambda x:(x['file'].encode('utf8'),x['capture_id']))
    receipts=[];problems=[];seen={};accepted={};used=0;last=None;rejections=0
    tolerance=policy['close_tolerance_ms']
    within=Q<=F and (D0<=F<=D0+tolerance if trigger['kind']=='deadline' else Q<D0 and F<=D0)
    if trigger['tolerance_ms']!=tolerance:
        problems.append('policy_tolerance_conflict');within=False
    for e in live+snapshots:
        cid=e['capture_id'];t=e['captured_at_ms'];is_live=e['basis']=='live_capture'
        if cid in seen:
            if seen[cid]!=e:problems.append('capture_id_conflict') # defensive integrity signal, outside valid-input vectors
            continue
        seen[cid]=e
        if is_live and t>=Q:
            problems.append('R.capture_after_close');continue
        if not is_live and t!=F:
            problems.append('snapshot_time_mismatch');continue
        size=e['bytes'];raw=e['raw_sha256'];dup=None
        if not e['complete']:status='unreadable';size=None;raw=None
        elif size>policy['max_candidate_bytes']:status='oversize';raw=None
        elif raw in accepted:status='duplicate';dup=accepted[raw]
        elif is_live and last is not None and t-last<policy['min_interval_ms']:status='rate_limited'
        elif len(accepted)>=policy['max_candidates'] or used+size>policy['max_total_candidate_bytes']:status='over_quota'
        else:status='accepted'
        if status!='accepted':
            rejections+=1
            if rejections>policy['max_rejections']:continue
        seq=len(receipts)+1
        if status=='accepted':accepted[raw]=seq;used+=size;last=t
        receipts.append(dict(schema='lab/candidate-receipt@3',run_id=run,attempt=attempt,seq=seq,capture_id=cid,
                    file=e['file'],basis=e['basis'],captured_at_ms=t,bytes=size,raw_sha256=raw,
                    bytes_read=e['bytes_read'],status=status,duplicate_of_seq=dup))
    close=dict(schema='lab/attempt-close@1',run_id=run,attempt=attempt,**trigger,within_tolerance=within,
               rejections_total=rejections,rejections_recorded=min(rejections,policy['max_rejections']))
    return receipts,close,problems

def select(receipts,close,verdicts,rule):
    accepted={x['seq']:x for x in receipts if x['status']=='accepted'}
    identity=(close['run_id'],close['attempt'])
    if any((r['run_id'],r['attempt'])!=identity for r in receipts):raise ValueError('receipt identity')
    by_seq={v['candidate_seq']:v for v in verdicts}
    if len(by_seq)!=len(verdicts) or set(by_seq)!=set(accepted):raise ValueError('incomplete or unexpected verdicts')
    c=[]
    for seq,v in sorted(by_seq.items()):
        if (v['run_id'],v['attempt'])!=identity or v['schedule_raw']!=accepted[seq]['raw_sha256']:raise ValueError('verdict identity')
        c.append(dict(seq=seq,verdict=p.digest(v),status=v['status'],objective=v['objective']))
    good=[x for x in c if x['status']=='valid']
    win=None
    if not close['within_tolerance']:outcome='infra_failure'
    elif not c:outcome='no_submission'
    elif not good:outcome='no_valid_candidate'
    else:
        outcome='selected'
        win=(min(good,key=lambda x:(x['objective'],x['seq'])) if rule=='best_valid_before_deadline' else max(good,key=lambda x:x['seq']))['seq']
    return dict(schema='lab/selection@2',run_id=identity[0],attempt=identity[1],close=p.digest(close),
                rule=rule,candidates=c,outcome=outcome,selected_seq=win)

def signed_check(v):
    v=deepcopy(v);sig=v['receipt'].pop('sig')
    return hmac.compare_digest(sig,hmac.new(b'demo-key-not-secret',p.compact(v),hashlib.sha256).hexdigest())
def run():
    vectors=read(E/'protocol-vectors.json')
    actual={}
    for x in vectors:
        a,c,err=intake(x['events'],x['protocol'],x['close'])
        actual[x['name']]=dict(receipts=a,close=c,problems=err)
    p.write(D/'protocol-computed.json',actual)
    report={}
    for x in vectors:
        a=actual[x['name']];expected=x['expect']
        rows=[[z[f] for f in ('seq','file','status','duplicate_of_seq')] for z in a['receipts']]
        fields=dict(receipts=rows,within_tolerance=a['close']['within_tolerance'],problems=a['problems'])
        report[x['name']]=dict(match=fields==expected,got=fields,expected=expected)
        if fields!=expected: print(x['name'],'summary format/mismatch',fields,expected)
    p.write(D/'protocol-comparison.json',report)
    # events.json contains no close trigger, attempt identity or verdicts. Copy only exogenous fields.
    envelope=read(CH/'attempt-close.json');meta={k:envelope[k] for k in ('kind','deadline_ms','requested_ms','confirmed_ms','tolerance_ms','snapshot_id')}
    cfg=read(E/'runtime/runspec.json')['protocol']
    rs,cl,err=intake(read(CH/'events.json'),cfg,meta,envelope['run_id'],envelope['attempt'])
    vs=[read(f) for f in sorted(CH.glob('verdict-*.json'))]
    sel=select(rs,cl,vs,cfg['selection'])
    rebuilt=dict(receipts=rs,close=cl,selection=sel,problems=err)
    p.write(D/'chain-computed.json',rebuilt)
    files={'attempt-close':cl,'selection':sel,**{'receipt-'+str(r['seq']):r for r in rs}}
    comparisons={key:val==read(CH/(key+'.json')) for key,val in files.items()}
    assert len(rs)==len(list(CH.glob('receipt-*.json')))
    p.write(D/'chain-comparison.json',{'fieldwise_equal':comparisons,'verdict_hmac':[signed_check(v) for v in vs],'problems':err})
    print('chain',comparisons,'signatures',list(map(signed_check,vs)))
    print('vectors',sum(v['match'] for v in report.values()),'/',len(report))
if __name__=='__main__':run()
