"""Review-only structural profile and semantic checks for the fixtures; not a production referee."""
import hashlib
import json
import gzip
from pathlib import Path
from jsonschema import Draft202012Validator

D = Path(__file__).resolve().parent
def read(name):
    return json.loads((D/(name+".json")).read_bytes())
def sha(raw):
    return "sha256:"+hashlib.sha256(raw).hexdigest()
def bytes_of(x):
    return json.dumps(x,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()
def obj(**fields):
    return {"type":"object","properties":fields,"required":list(fields),"additionalProperties":False}
def array(items):
    return {"type":"array","items":items}
def const(value):
    return {"const":value}

s={"type":"string"}
h={"type":"string","pattern":"^sha256:[0-9a-f]{64}$"}
i={"type":"integer","minimum":0}
boolean={"type":"boolean"}
def variants(*schemas):
    return {"oneOf":list(schemas)}
machine = variants(obj(id=s,kind={"enum":["buffer","discrete"]}),
                   obj(id=s,kind=const("batch"),capacity=i,balance=s))
profiles = {
    "instance":obj(schema=const("fsp-bpm-lb-t/instance@1"),time_unit=s,robot=obj(id=s),
                   machines=array(machine),transport=obj(order=array(s),matrix=array(array(i))),
                   jobs=array(obj(id=s,qty=i,ops=array(obj(id=s,machine=s,p=i))))),
    "rules":obj(schema=const("fsp-bpm-lb-t/rules@1"),id=s,transport_qty_mode=s,
                virtual_balance=obj(allowed=boolean,qty=i,unload=s),end_at_buffer=boolean,
                empty_travel=s,buffer_capacity=s,capacity_check=s,objective=s),
    "schedule":obj(schema=const("fsp-bpm-lb-t/schedule@1"),instance=h,rules=h,
                   virtual_jobs=array(obj(id=s,qty=i)),
                   batches=array(obj(id=s,machine=s,members=array(s),start=i,end=i)),
                   events=array(variants(obj(type=const("transport"),robot=s,load=array(s),
                           **{"from":s,"to":s},start=i,end=i,reason={"enum":["route","unblock","balance","return"]}),
                           obj(type=const("process"),op=s,machine=s,start=i,end=i),
                           obj(type=const("process"),op=s,batch=s,start=i,end=i))),
                   claimed_objective=i,provenance=s),
    "verdict":obj(schema=const("lab/verdict@1"),run_id=s,instance=h,rules=h,checker=h,
                  schedule=h,feasible=boolean,objective={"type":["integer","null"]},
                  claimed_objective=i,violations=array(obj(constraint=s,refs=array(s),detail=s)),receipt=s)
}
def validate_shape(kind,x):
    Draft202012Validator(profiles[kind]).validate(x)

def check(inst, rules, sol):
    # Explicit assumptions: whole-job moves, ignored reposition, V created on demand,
    # batch entry requires ALL prior occupants' exit transports to have finished.
    assert sol["instance"] == sha(bytes_of(inst)) and sol["rules"] == sha(bytes_of(rules))
    jobs={j["id"]:j for j in inst["jobs"]}
    machine={m["id"]:m for m in inst["machines"]}
    batches={b["id"]:b for b in sol["batches"]}
    quantity={j:x["qty"] for j,x in jobs.items()}
    quantity.update({x["id"]:x["qty"] for x in sol["virtual_jobs"]})
    ot=[e for e in sol["events"] if e["type"]=="transport"]
    op=[e for e in sol["events"] if e["type"]=="process"]
    before=sorted(ot,key=lambda e:e["start"])
    assert all(a["end"]<=b["start"] for a,b in zip(before,before[1:]))
    order=inst["transport"]["order"]
    for e in ot:
        assert len(e["load"])==1
        mult=1
        if rules["transport_qty_mode"]=="enter_exit_bpm_by_units" and any(machine[e[k]]["kind"]=="batch" for k in ("from","to")):
            mult=quantity[e["load"][0]]
        assert e["end"]-e["start"]==mult*inst["transport"]["matrix"][order.index(e["from"])][order.index(e["to"])]
    process_by_id={e["op"]:e for e in op}
    assert len(op)==len(process_by_id)==sum(len(j["ops"]) for j in jobs.values())
    visits=[]
    for j,job in jobs.items():
        trips=sorted((e for e in ot if e["load"]==[j]),key=lambda e:e["start"])
        assert len(trips)==len(job["ops"])  # fixture scope: no optional detours
        pos="M0"; last=0
        for n,(o,arrival) in enumerate(zip(job["ops"],trips)):
            p=process_by_id[o["id"]]
            k=o["machine"]
            assert arrival["from"]==pos and arrival["to"]==k and arrival["start"]>=last
            assert p["start"]>=arrival["end"] and p["end"]-p["start"]==o["p"]
            if "batch" in p:
                b=batches[p["batch"]]
                assert j in b["members"] and (b["machine"],b["start"],b["end"])==(k,p["start"],p["end"])
            else:
                assert p["machine"]==k
            if machine[k]["kind"]=="discrete":
                exit_end=trips[n+1]["end"] if n+1<len(trips) else float("inf")
                visits.append((k,arrival["start"],exit_end,o["id"]))
            pos,last=k,p["end"]
    for b in batches.values():
        q=sum(quantity[x] for x in b["members"])
        assert q<=machine[b["machine"]]["capacity"] and q%2==0
        for jid in b["members"]:
            assert any(e["load"]==[jid] and e["to"]==b["machine"] and e["end"]<=b["start"] for e in ot)
    violations=[]
    for a,b in zip(sorted(batches.values(),key=lambda x:x["start"]),sorted(batches.values(),key=lambda x:x["start"])[1:]):
        first_in=min(e["start"] for e in ot if e["to"]==b["machine"] and e["load"][0] in b["members"])
        for jid in a["members"]:
            if jid not in jobs and rules["virtual_balance"]["unload"]=="none":
                continue
            if not any(e["load"]==[jid] and e["from"]==a["machine"] and a["end"]<=e["start"] and e["end"]<=first_in for e in ot):
                violations.append(dict(constraint="C5.batch_release",refs=[a["id"],b["id"],jid],detail="previous batch not cleared before incoming trip"))
    for n,(k,_,exit_end,opid) in enumerate(sorted(visits)):
        for k2,entry,_,opid2 in sorted(visits)[n+1:]:
            if k==k2 and entry<exit_end:
                violations.append(dict(constraint="C4.zero_buffer",refs=[opid,opid2],
                    detail=f"{k}: incoming trip starts at {entry}, previous outgoing trip ends at {exit_end:g}"))
    objective=max(process_by_id[j["ops"][-1]["id"]]["end"] for j in jobs.values())
    assert objective==sol["claimed_objective"]
    return violations,objective

cases=[("app.single","app","single",732),("app.units","app","units",760),
       ("g11.none","g11","g11.none",24),("g11.single_transfer","g11","g11.single_transfer",25),
       ("overlap","overlap","single",None),("blocked","overlap","single",None)]
for name,iname,rname,expected in cases:
    I,R,S=read(iname+".instance"),read(rname+".rules"),read(name+".schedule")
    for kind,x in zip(("instance","rules","schedule"),(I,R,S)): validate_shape(kind,x)
    errors,objective=check(I,R,S)
    assert (objective if not errors else None)==expected
    if expected is None:
        assert len(errors)==1 and errors[0]["refs"]==["J1.1","J2.1"]
    verdict=dict(schema="lab/verdict@1",run_id="review-"+name,instance=S["instance"],rules=S["rules"],
                 checker=sha(Path(__file__).read_bytes()),schedule=sha(bytes_of(S)),feasible=not errors,
                 objective=expected,claimed_objective=S["claimed_objective"],violations=errors)
    verdict["receipt"]=sha(bytes_of(verdict))  # demo digest, excludes receipt; not a signature
    validate_shape("verdict",verdict)
    (D/(name+".verdict.json")).write_bytes(bytes_of(verdict))
    print(name, "events",len(S["events"]),"raw/gzip",len(bytes_of(S)),len(gzip.compress(bytes_of(S),mtime=0)),
          "objective",expected, "issues",errors)
R=read("g11.single_transfer.rules")
S=read("g11.none.schedule"); S["rules"]=sha(bytes_of(R))
errs,_=check(read("g11.instance"),R,S)
assert errs and errs[0]["constraint"]=="C5.batch_release"
print("rebind g11.none -> single_transfer:",errs)
sapp=read("app.units.schedule")
cp=[e["end"] for e in sapp["events"] if e["type"]=="process"]
import contextlib,io,runpy
with contextlib.redirect_stdout(io.StringIO()):
    from_pdf=runpy.run_path(str(D.parent/"check_a.py"))["rows"]
assert cp==[from_pdf[j][2] for j in range(1,42)]
print("app.units: 41/41 process ends match Table A.2")
