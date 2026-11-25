# Origin: Codex R10 independent probe (docs/discussion/codex-scratch/r10/), copied verbatim except the
# spec-location and output-location lines. Maintained by Codex. It must NEVER import or read
# spec/schema-v3/ding_m0_ref.py or build_examples.py (ci/check.sh enforces this).
"""Offline independent replay of v3.1.1 §7–9. Never imports the reference or builder."""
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
    if trigger.get('tolerance_ms',tolerance)!=tolerance:problems.append('R.close_tolerance_conflict')
    if F<Q:problems.append('R.close_inverted')
    if trigger['kind']=='deadline' and Q<D0:problems.append('R.close_premature')
    within=not problems and (F-D0<=tolerance if trigger['kind']=='deadline' else Q<D0 and F<=D0)
    trigger={**trigger,'tolerance_ms':tolerance}
    for e in live+snapshots:
        cid=e['capture_id'];t=e['captured_at_ms'];is_live=e['basis']=='live_capture'
        if cid in seen:
            if seen[cid]!=e:problems.append('R.capture_id_conflict')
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

class BindingError(ValueError):
    code='S.binding'

def select(receipts,close,verdicts_by_seq,rule,manifest=None,checker=None):
    identity=(close['run_id'],close['attempt'])
    accepted={}
    for receipt in receipts:
        if (receipt['run_id'],receipt['attempt'])!=identity: raise BindingError('receipt attempt mismatch')
        if receipt['status']=='accepted':
            seq=receipt['seq']
            if seq in accepted:raise BindingError('duplicate accepted receipt sequence')
            accepted[seq]=receipt
    if set(verdicts_by_seq)!=set(accepted):raise BindingError('missing or extra verdict')
    c=[]
    for seq,v in sorted(verdicts_by_seq.items()):
        if (v['run_id'],v['attempt'])!=identity or v['candidate_seq']!=seq or v['schedule_raw']!=accepted[seq]['raw_sha256']:
            raise BindingError('verdict does not match accepted receipt')
        if manifest is not None and v['manifest']!=manifest:raise BindingError('manifest mismatch')
        if checker is not None and v['checker']!=checker:raise BindingError('checker mismatch')
        c.append(dict(seq=seq,verdict=p.digest(v),status=v['status'],objective=v['objective']))
    good=[x for x in c if x['status']=='valid']
    win=None
    if not close['within_tolerance']:
        outcome='infra_failure';c=[]  # §9.4: selection cohort is empty when scoring is disabled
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
    p.write(p.OUT/'protocol-computed.json',actual)
    report={}
    for x in vectors:
        a=actual[x['name']];expected=x['expect']
        rows=[[z[f] for f in ('seq','file','status','duplicate_of_seq')] for z in a['receipts']]
        fields=dict(receipts=rows,within_tolerance=a['close']['within_tolerance'],problems=a['problems'])
        report[x['name']]=dict(match=fields==expected,got=fields,expected=expected)
        if fields!=expected: print(x['name'],'summary format/mismatch',fields,expected)
    p.write(p.OUT/'protocol-comparison.json',report)
    # Capture inputs, close trigger and frozen context are read from the chain alone.
    envelope=read(CH/'manifest.json');meta=read(CH/'close-input.json');cfg=read(CH/'protocol.json')
    assert p.digest(cfg)==envelope['protocol']
    rs,cl,err=intake(read(CH/'events.json'),cfg,meta,envelope['run_id'],envelope['attempt'])
    vs={int(f.stem.split('-')[1]):read(f) for f in CH.glob('verdict-*.json')}
    sel=select(rs,cl,vs,cfg['selection'],p.digest(envelope),envelope['checker'])
    rebuilt=dict(receipts=rs,close=cl,selection=sel,problems=err)
    p.write(p.OUT/'chain-computed.json',rebuilt)
    files={'attempt-close':cl,'selection':sel,**{'receipt-'+str(r['seq']):r for r in rs}}
    comparisons={key:val==read(CH/(key+'.json')) for key,val in files.items()}
    assert len(rs)==len(list(CH.glob('receipt-*.json')))
    p.write(p.OUT/'chain-comparison.json',{'fieldwise_equal':comparisons,'verdict_hmac':[signed_check(v) for v in vs.values()],'problems':err})
    print('chain',comparisons,'signatures',list(map(signed_check,vs.values())))
    print('vectors',sum(v['match'] for v in report.values()),'/',len(report))
    assert len(report)==len(vectors)==14 and all(v['match'] for v in report.values())
    assert all(comparisons.values()) and not err and all(map(signed_check,vs.values()))
if __name__=='__main__':run()
