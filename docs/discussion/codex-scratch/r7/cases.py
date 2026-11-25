"""Make harmless synthetic conformance counterexamples, using only the published schemas."""
import copy
import importlib.util
import json
from pathlib import Path
P=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location("review_probe",P/"probe.py")
probe=importlib.util.module_from_spec(spec);spec.loader.exec_module(probe)
A=P/"attacks"
out={}
def write(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=True,indent=2)+"\n")
def schedule_case(name,I,R,S):
    S.update(instance=probe.hashobj(I),rules=probe.hashobj(R))
    folder=A/name;folder.mkdir(exist_ok=True)
    for kind,data in zip(("instance","rules","schedule"),(I,R,S)):
        probe.check_shape(kind,data); write(folder/(kind+".json"),data)
    out[name]=probe.judge(I,R,S)
def small():
    I,R,S=probe.objects(probe.EX/"zero-buffer-blocked")
    I["machines"][0]["capacity_lots"]=1
    I["jobs"]=[{"id":"J1","qty":1,"route":[{"id":"O1","machine":"M1","p":2},{"id":"O2","machine":"M1","p":2}]}]
    S["transports"]=[
        {"id":"A","purpose":"route","op":"O1","lot":"J1","from":"M0","to":"M1","start":0,"end":1},
        {"id":"B","purpose":"unblock","after_op":"O1","lot":"J1","from":"M1","to":"M0","start":3,"end":4},
        {"id":"C","purpose":"route","op":"O2","lot":"J1","from":"M0","to":"M1","start":4,"end":5}]
    S["processes"]=[dict(op="O1",start=1,end=3),dict(op="O2",start=5,end=7)]
    S["claimed_objective"]=7
    return I,R,S
I,R,S=small()
schedule_case("same-tick-unblock-return",I,R,S)
S=copy.deepcopy(S); S["transports"].pop(1); S["transports"][1].update(start=3,end=3)
S["transports"][1]["from"]="M1"
S["processes"][1].update(start=3,end=5); S["claimed_objective"]=5
schedule_case("zero-self-route",I,R,S)
I,R,S=small();I["jobs"][0]["route"].pop();I["machines"][0]["capacity_lots"]=1
S["processes"].pop();S["transports"].pop();S["claimed_objective"]=3
schedule_case("terminal-unblock",I,R,S)
I,R,S=probe.objects(probe.EX/"g11-trip")
# Put a batch start one tick before the last virtual arrival, preserving duration.
b=S["batches"][0]; b.update(start=1,end=11);S["processes"][0].update(start=1,end=11)
schedule_case("batch-too-early",I,R,S)
I,R,S=probe.objects(probe.EX/"g11-trip")
I["jobs"][1]["qty"]=1;S["batches"][1]["virtual"]=["V1"]
schedule_case("virtual-in-two-batches",I,R,S)
I,R,S=probe.objects(probe.EX/"g11-none")
# All operations still have route rows, queues continuous per actual lot, but transported
# identities are swapped. A reference-count-only checker connects J2's movement to J1.1.
for t in S["transports"]:
    if t.get("op")=="J1.1":t["lot"]="J2"
    elif t.get("op")=="J2.1":t["lot"]="J1"
    elif t.get("op")=="J1.2":t["lot"]="J2"
schedule_case("borrowed-route",I,R,S)
I,R,S=probe.objects(probe.EX/"g11-none");S["transports"]=[t for t in S["transports"] if t.get("op")!="J2.1"]
schedule_case("missing-route",I,R,S)
I,R,S=probe.objects(probe.EX/"g11-none")
for v in S["virtual_units"]:v["id"]="J1"
S["batches"][0]["virtual"]=["J1"];S["transports"][1]["lot"]="J1"
schedule_case("ambiguous-lot-id",I,R,S)
I,R,S=probe.objects(probe.EX/"g11-none"); I["machines"][0]["capacity_lots"]=1
schedule_case("initial-overflow",I,R,S)
I,R,S=probe.objects(probe.EX/"g11-none");S["claimed_objective"]=0
schedule_case("wrong-claim",I,R,S)

runtime=probe.EX/"runtime-samples"
def rt(name,kind,data):
    probe.check_shape(kind,data);write(A/(name+".json"),data)
    out[name]={"schema_accepts":True}
v=probe.read(runtime/"verdict.json");v.update(status="valid",objective=9,violations=[],candidate_seq=None,schedule_raw=None,schedule_canonical=None)
rt("valid-without-candidate","verdict",v)
rec=probe.read(runtime/"candidate-receipt.json");rec["received_at_ms"]=rec["deadline_ms"]
rt("accepted-at-deadline","candidate-receipt",rec)
rs=probe.read(runtime/"runspec.json")
for name,budget in (("budget60",60),("budget600",600)):
    r=copy.deepcopy(rs);r["budget"]["cpu_seconds"]=budget;rt(name,"runspec",r)
rs["budget"]["counted_phases"]=[]
rt("empty-counted-phases","runspec",rs)
# Touching reservations of different lots [0,6) and [6,inf); M0 full at t=0.
I,R,S=probe.objects(probe.EX/"zero-buffer-blocked")
for t in S["transports"]:
    if t["id"]=="T2":t.update(start=6,end=7)
    if t["id"]=="T3":t.update(start=5,end=6)
for p in S["processes"]:
    if p["op"]=="J1.2":p.update(start=6,end=6)
    if p["op"]=="J2.1":p.update(start=7,end=9)
schedule_case("touching-real-reservations",I,R,S)

# Two directions of noncanonical text: escaped lone surrogate and a trailing LF in an id.
rs=probe.read(runtime/"runspec.json");rs["params"]["comment"]="\ud800"
rt("lone-surrogate","runspec",rs)
v=probe.read(runtime/"verdict.json");v["run_id"]="demo\n"
rt("terminal-newline-id","verdict",v)
write(P/"attack-results.json",out)
for k,v in out.items(): print(k,v.get("status","structural pass"), [x["code"] for x in v.get("violations",[])])
