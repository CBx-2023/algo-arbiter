"""Independent schedule semantics for the review corpus. No imports from the authoring tools."""
from collections import Counter, defaultdict
from pathlib import Path
import hashlib
import json
import math
from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
SCHEMA = HERE.parents[1] / "schema-v2"
EX = SCHEMA / "examples"
def read(p):
    return json.loads(p.read_text(encoding="utf-8"))
def hashobj(obj):
    raw = json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()
def check_shape(kind, data):
    path, = (SCHEMA/"schemas").glob(kind+"-*.schema.json")
    Draft202012Validator(read(path)).validate(data)
def objects(folder):
    return [read(folder/(k+".json")) for k in ("instance","rules","schedule")]
def ref(kind,ident):
    return dict(kind=kind,id=ident)

def judge(I,R,S):
    # Scope: in-memory, structurally validated JSON; test corpus, not a hostile-file parser.
    for kind,data in zip(("instance","rules","schedule"),(I,R,S)):
        check_shape(kind,data)
    err=[]
    def flag(code,*refs,resource=None,window=None):
        d=dict(code=code, refs=[ref(k,v) for k,v in refs])
        if resource is not None: d["resource"]=resource
        if window is not None: d["window"]=[None if math.isinf(n) else n for n in window]
        err.append(d)
    def result(status,obj=None):
        return dict(status=status,objective=obj,violations=err)
    M={m["id"]:m for m in I["machines"]}
    buffers = [k for k,m in M.items() if m["kind"]=="buffer"]
    ids=[m["id"] for m in I["machines"]]+[j["id"] for j in I["jobs"]]+[o["id"] for j in I["jobs"] for o in j["route"]]
    if len(ids)!=len(set(ids)):flag("I.unique_ids")
    if "SUPPLY" in ids:flag("I.reserved_id")
    if len(buffers)!=1:flag("I.one_buffer")
    if I["robot"]["home"] not in buffers:flag("I.robot_home")
    order=I["transport"]["order"]; mat=I["transport"]["matrix"]
    if set(order)!=set(M):flag("I.order_bijection")
    if len(mat)!=len(order) or any(len(r)!=len(order) for r in mat):flag("I.matrix_shape")
    elif any(mat[n][n]!=0 for n in range(len(order))):flag("I.diag_zero")
    for j in I["jobs"]:
        for o in j["route"]:
            m=M.get(o["machine"])
            if not m:flag("I.op_machine_known")
            elif m["kind"]=="buffer" and o["p"]!=0:flag("I.buffer_op_p0")
            elif m["kind"]=="batch" and j["qty"]>m["capacity"]:flag("I.qty_fits_batch")
    if err:return result("invalid_instance")
    buffer=buffers[0]
    jobs={j["id"]:j for j in I["jobs"]}
    op={o["id"]:o for j in jobs.values() for o in j["route"]}
    owner={o["id"]:k for k,j in jobs.items() for o in j["route"]}
    if len(jobs)>M[buffer]["capacity_lots"]:
        flag("I.initial_buffer")
        return result("invalid_instance") # no corresponding verdict enum
    trans=S["transports"]
    batches={b["id"]:b for b in S["batches"]}
    virtual={v["id"]:v["batch"] for v in S["virtual_units"]}
    proc={p["op"]:p for p in S["processes"]}
    for field in ("batches","transports","virtual_units"):
        if len({x["id"] for x in S[field]})!=len(S[field]): flag("S.dup_id")
    if set(virtual)&set(jobs): flag("S.dup_id") # global lot namespace, our interpretation
    L=len(op); B=sum(M[o["machine"]]["kind"]=="batch" for o in op.values())
    if len(trans)>2*L+2*B:
        flag("R.events")
        return result("resource_limit")
    if S["instance"]!=hashobj(I) or S["rules"]!=hashobj(R): flag("S.ref")
    trips=defaultdict(list); route={}; inbound=defaultdict(list); outbound=defaultdict(list)
    for t in trans:
        key=t["purpose"]; j=t["lot"]
        if t["from"] not in M.keys()|{"SUPPLY"} or t["to"] not in M.keys()|{"SUPPLY"}: flag("S.ref");continue
        if key in ("route","unblock"):
            o=t.get("op",t.get("after_op"))
            if o not in op or owner[o]!=j: flag("S.ref",("transport",t["id"]));continue
            if key=="route":
                if o in route: flag("S.coverage",("op",o))
                route[o]=t
                if t["to"]!=op[o]["machine"]: flag("C2.path",("transport",t["id"]))
        else:
            if j not in virtual or t["batch"] not in batches: flag("S.ref");continue
            if virtual[j]!=t["batch"]: flag("V.reuse",("virtual",j))
            (inbound if key=="balance_in" else outbound)[j].append(t)
        trips[j].append(t)
    if set(proc)!=set(op) or len(proc)!=len(S["processes"]) or set(route)!=set(op): flag("S.coverage")
    assigned=defaultdict(list)
    for b,g in batches.items():
        if g["machine"] not in M or M[g["machine"]]["kind"]!="batch": flag("S.ref")
        for o in g["ops"]:
            if o not in op: flag("S.ref");continue
            assigned[o].append(b)
        for v in g["virtual"]:
            if v not in virtual: flag("S.ref")
            elif virtual[v]!=b: flag("V.reuse",("virtual",v),("batch",b))
    for v,b in virtual.items():
        if b not in batches or v not in batches[b]["virtual"]: flag("S.ref",("virtual",v))
    for o,p in proc.items():
        if o not in op: continue
        k=op[o]["machine"]
        if (M[k]["kind"]=="batch" and (len(assigned[o])!=1 or p.get("batch") not in assigned[o])) or (M[k]["kind"]!="batch" and ("batch" in p or assigned[o])):
            flag("S.coverage",("op",o))
        if assigned[o] and any(batches[b]["machine"]!=k for b in assigned[o]): flag("S.coverage",("op",o))
    if any(x["code"].startswith("S.") for x in err): return result("invalid_format")

    order=I["transport"]["order"]; matrix=I["transport"]["matrix"]
    intervals=defaultdict(list); next_trip={}; inf=math.inf
    # Sweep all overlaps on the small corpus. Interval carries entry/exit reference.
    def sweep(rows,code,resource):
        active=[]
        for a,z,arr,dep in sorted(rows,key=lambda x:(x[0],x[1],str(x[2]))):
            active=[row for row in active if row[1]>a]
            for _,h,oldarr,olddep in active:
                flag(code,arr,olddep or oldarr,resource=resource,window=(a,min(z,h)))
            if z>a: active.append((a,z,arr,dep))
    sweep([(t["start"],t["end"],("transport",t["id"]),None) for t in trans],"C3.robot_overlap",I["robot"]["id"])
    for j,tlist in trips.items():
        tlist.sort(key=lambda x:(x["start"],x["end"],x["id"]))
        pos=buffer if j in jobs else "SUPPLY"
        last_route=None
        for n,t in enumerate(tlist):
            a,b=t["from"],t["to"]
            if pos!=a: flag("C2.path",("transport",t["id"]))
            pos=b
            d=matrix[order.index(buffer if a=="SUPPLY" else a)][order.index(buffer if b=="SUPPLY" else b)]
            q=jobs[j]["qty"] if j in jobs else 1
            if R["transport_time"]=="per_unit_at_batch" and any(M.get(k,{}).get("kind")=="batch" for k in (a,b)): d*=q
            if t["end"]-t["start"]!=d or d==0: flag("C6.transport_time",("transport",t["id"]))
            successor=tlist[n+1] if n+1<len(tlist) else None
            if t["purpose"]=="route":
                last_route=t["op"]
                next_trip[last_route]=successor
                if M.get(b,{}).get("kind")=="discrete":
                    intervals[b].append((t["start"], successor["end"] if successor else inf,("transport",t["id"]),
                                         ("transport",successor["id"]) if successor else None))
            if t["purpose"]=="unblock":
                o=t["after_op"]
                rr=[p["id"] for p in jobs[j]["route"]]; idx=rr.index(o)
                if (o!=last_route or a!=op[o]["machine"] or a==buffer or b!=buffer or t["start"]<proc[o]["end"]
                    or idx+1==len(rr) or not successor or successor.get("op")!=rr[idx+1]):
                    flag("C2.unblock",("transport",t["id"]),("op",o))
    for k,rows in intervals.items(): sweep(rows,"C4.zero_buffer",k)
    for j,data in jobs.items():
        last=0
        for step in data["route"]:
            o=step["id"]; p=proc[o]; t=route[o]; k=step["machine"]
            if t["start"]<last: flag("C2.route_order",("transport",t["id"]),("op",o))
            last=p["end"]
            if M[k]["kind"]!="batch":
                if p["start"]<t["end"]: flag("C7.wait_for_arrival",("process",o),("transport",t["id"]))
                if p["end"]-p["start"]!=step["p"] or (M[k]["kind"]!="buffer" and step["p"]==0): flag("C8.process_duration",("process",o))
    # Count half-open buffer occupancy. At a shared tick apply the net change.
    delta=Counter({0:len(jobs)})
    for t in trans:
        if t["lot"] in jobs:
            if t["from"]==buffer: delta[t["start"]]-=1
            if t["to"]==buffer: delta[t["end"]]+=1
    occupancy=0
    for tick in sorted(delta):
        occupancy+=delta[tick]
        if occupancy>M[buffer]["capacity_lots"]:flag("C0.buffer_capacity",resource=buffer)

    windows=defaultdict(list)
    for b,g in batches.items():
        k=g["machine"]; cap=M[k]["capacity"]; vs=g["virtual"]; ops=g["ops"]
        total=sum(jobs[owner[o]]["qty"] for o in ops)
        def balanced(r):
            return r%2==0 if M[k]["layout"]=="cross" else r not in (1,cap-1)
        if not balanced(total+len(vs)) or len(vs)!=int(not balanced(total)): flag("B.balance",("batch",b))
        if total+len(vs)>cap: flag("C13.capacity",("batch",b))
        if g["end"]-g["start"]!=max(op[o]["p"] for o in ops) or g["end"]<=g["start"]:flag("C10.batch_duration",("batch",b))
        starts=[]; releases=[g["end"]]
        for o in ops:
            t=route[o]; p=proc[o]; starts.append(t["start"])
            if t["end"]>g["start"] or (p["start"],p["end"])!=(g["start"],g["end"]):
                flag("C9.batch_sync",("batch",b),("transport",t["id"]))
            u=next_trip[o]; releases.append(u["end"] if u else inf)
        for v in vs:
            vi=inbound[v]; vo=outbound[v]
            if len(vi)!=1 or any((t["from"],t["to"])!=("SUPPLY",k) for t in vi):flag("V.supply_missing",("virtual",v),("batch",b))
            for t in vi:
                starts.append(t["start"])
                if t["end"]>g["start"]:flag("C9.batch_sync",("batch",b),("transport",t["id"]))
            if R["batch"]["virtual"]["unload"]=="none":
                if vo:flag("V.unload_forbidden",("virtual",v),("batch",b))
            elif len(vo)!=1 or any(t["start"]<g["end"] or (t["from"],t["to"])!=(k,"SUPPLY") for t in vo):
                flag("V.unload_missing",("virtual",v),("batch",b)); releases.append(inf)
            else: releases.append(vo[0]["end"])
        windows[k].append((min(starts),max(releases),("batch",b),None))
    for k,rows in windows.items():sweep(rows,"C5.batch_release",k)
    objective=max(proc[j["route"][-1]["id"]]["end"] for j in jobs.values())
    return result("infeasible") if err else result("valid",objective)

def matches(exp,got):
    def includes(required,actual):
        return all(set((r["kind"],r["id"]) for r in value).issubset({(r["kind"],r["id"]) for r in actual.get(key,[])})
                   if key=="refs" else value==actual.get(key) for key,value in required.items())
    return ((exp["status"],exp["objective"])==(got["status"],got["objective"]) and
            all(any(includes(x,y) for y in got["violations"]) for x in exp["violations_include"]))

if __name__=="__main__":
    output={}
    for f in sorted(EX.glob("*/schedule.json")):
        got=judge(*objects(f.parent))
        exp=read(f.parent/"expect.json")  # only read after computing verdict
        output[f.parent.name]={"computed":got,"expected":exp,"matches":matches(exp,got)}
    (HERE/"golden-results.json").write_text(json.dumps(output,indent=2))
    for name,v in output.items():print(name,v["matches"],v["computed"])
