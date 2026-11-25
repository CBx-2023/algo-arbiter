"""Write D2-shaped fixtures. No extensions in any instance/rules/schedule."""
from pathlib import Path
import contextlib
import hashlib
import io
import json
import runpy

HERE = Path(__file__).resolve().parent

def encoded(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()

def digest(obj):
    return "sha256:" + hashlib.sha256(encoded(obj)).hexdigest()

def write(name, obj):
    (HERE / (name + ".json")).write_bytes(encoded(obj))

def instance(matrix, jobs, capacity):
    order = [f"M{k}" for k in range(len(matrix))]
    machines = [dict(id=k, kind="buffer" if k == "M0" else "discrete") for k in order]
    machines[-1].update(kind="batch", capacity=capacity, balance="even")
    return dict(schema="fsp-bpm-lb-t/instance@1", time_unit="0.1min", machines=machines,
                robot={"id":"R1"}, transport=dict(order=order, matrix=matrix), jobs=jobs)

def job(i, qty, route):
    return dict(id=i, qty=qty, ops=[dict(id=f"{i}.{n}", machine=k, p=p)
                                    for n, (k,p) in enumerate(route, 1)])

def rules(name, mode="none", unload="none"):
    return dict(schema="fsp-bpm-lb-t/rules@1", id=name, transport_qty_mode=mode,
                virtual_balance=dict(allowed=True,qty=1,unload=unload), end_at_buffer=False,
                empty_travel="ignored", buffer_capacity="n_jobs", capacity_check="after_balance",
                objective="makespan_real_jobs")

def move(j, a, b, start, end, reason="route"):
    return {"type":"transport","robot":"R1","load":[j],"from":a,"to":b,
            "start":start,"end":end,"reason":reason}

def process(op, machine, start, end, batch=None):
    target = {"batch":batch} if batch else {"machine":machine}
    return dict(type="process",op=op,start=start,end=end,**target)

def batch(i, machine, members, start, end):
    return dict(id=i,machine=machine,members=members,start=start,end=end)

def sched(inst, rule, events, batches, virtual, objective):
    return dict(schema="fsp-bpm-lb-t/schedule@1",instance=digest(inst), rules=digest(rule),
                virtual_jobs=virtual,batches=batches,events=events,claimed_objective=objective,
                provenance="constructed")

# Use the already independently transcribed A.1/A.2; generator consumes machine and TP only.
with contextlib.redirect_stdout(io.StringIO()):
    src = runpy.run_path(str(HERE.parent / "check_a.py"))
matrix, rows = src["matrix"], src["rows"]
app = instance(matrix,[job("J1",3,[(f"M{k}",p) for j,(k,p,cp) in sorted(rows.items())])],12)
write("app.instance",app)
v = [{"id":"V1","qty":1}]
for name,weighted in [("single",False),("units",True)]:
    rule = rules(name,"enter_exit_bpm_by_units" if weighted else "none")
    write(name+".rules",rule)
    t,prev,ev,bs = 0,0,[],[]
    for n,(k,p,_) in sorted(rows.items()):
        duration = matrix[prev][k] * (3 if weighted and 8 in (prev,k) else 1)
        ev.append(move("J1",f"M{prev}",f"M{k}",t,t+duration))
        t += duration
        if k == 8:
            ev.append(move("V1","M0","M8",t,t+matrix[0][8],"balance"))
            t += matrix[0][8]
            bs.append(batch("B1","M8",["J1","V1"],t,t+p))
        ev.append(process(f"J1.{n}",f"M{k}",t,t+p,"B1" if k==8 else None))
        t += p
        prev = k
    write("app."+name+".schedule",sched(app,rule,ev,bs,v,t))

g = instance([[0,1,1],[1,0,1],[1,1,0]],
             [job("J1",1,[("M2",10),("M1",2)]),job("J2",2,[("M2",10)])],2)
write("g11.instance",g)
for unload in ("none","single_transfer"):
    rule = rules("g11-"+unload,unload=unload)
    write("g11."+unload+".rules",rule)
    next_in = 13 + (unload=="single_transfer")
    ev = [move("J1","M0","M2",0,1),move("V1","M0","M2",1,2,"balance"),
          process("J1.1","M2",2,12,"B1"),move("J1","M2","M1",12,13),
          process("J1.2","M1",13,15)]
    if unload=="single_transfer":
        ev.append(move("V1","M2","M0",13,14,"balance"))
    ev.extend([move("J2","M0","M2",next_in,next_in+1),
               process("J2.1","M2",next_in+1,next_in+11,"B2")])
    bs = [batch("B1","M2",["J1","V1"],2,12),batch("B2","M2",["J2"],next_in+1,next_in+11)]
    write("g11."+unload+".schedule",sched(g,rule,ev,bs,v,next_in+11))

# Vary the second arrival to distinguish processing overlap from blocking after completion.
bad = instance([[0,1,1],[1,0,1],[1,1,0]],
               [job("J1",1,[("M1",4),("M0",0)]),job("J2",1,[("M1",2)])],2)
write("overlap.instance",bad)
base = rules("single")
for name,depart,pickup in [("overlap",2,6),("blocked",5,8)]:
    ev=[move("J1","M0","M1",0,1),process("J1.1","M1",1,5),
        move("J2","M0","M1",depart,depart+1),process("J2.1","M1",depart+1,depart+3),
        move("J1","M1","M0",pickup,pickup+1),process("J1.2","M0",pickup+1,pickup+1)]
    write(name+".schedule",sched(bad,base,ev,[],[],pickup+1))
