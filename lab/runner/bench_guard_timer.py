from pathlib import Path
import json, math, sys, threading, time
N=30
advance_ns=12_000_000
anchor=time.monotonic_ns()+3_200_000_000
rows=[{} for _ in range(N)]
def run(i,strategy):
    # Same logical D for the two paired waiters; <two wake-ups> per mode, no spin.
    event=threading.Event()
    D=anchor+i*100_000_000
    if strategy=='two_waits':
        event.wait((D-time.monotonic_ns()-advance_ns)/1e9)
    while True:
        left=D-time.monotonic_ns()
        if left<=0:break
        event.wait(left/1e9)
    rows[i][strategy]=(time.monotonic_ns()-D)/1e6
threads=[]
for i in range(N):
    for mode in (('one_wait','two_waits') if i%2==0 else ('two_waits','one_wait')):
        t=threading.Thread(target=run,args=(i,mode));t.start();threads.append(t)
for t in threads:t.join()
out={'method':'paired host monotonic D; no Docker; N=30 at 100ms intervals; same D for each pair','prewake_ms':advance_ns/1e6,'rows':rows}
for mode in rows[0]:
    s=sorted(x[mode] for x in rows)
    print(mode,{'P50':s[14],'P95':s[28],'max':s[29]})
Path(sys.argv[1]).write_text(json.dumps(out,indent=2))
