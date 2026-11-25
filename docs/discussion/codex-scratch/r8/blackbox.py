"""Post-blind comparison only; use the published callable surface, not its source."""
import importlib.util, json
from pathlib import Path
D=Path(__file__).resolve().parent
P=D.parents[1]/'schema-v3'
sp=importlib.util.spec_from_file_location("v3published",P/'ding_m0_ref.py')
ref=importlib.util.module_from_spec(sp);sp.loader.exec_module(ref)
schemas=ref.load_validators(P/'schemas')
def read(path):return json.loads(path.read_bytes())
results={}
for f in sorted((D/'attacks').glob('*/schedule.json')):
    i=read(f.parent/'instance.json');r=read(f.parent/'rules.json')
    try:results[f.parent.name]=ref.judge(i,r,f.read_bytes(),schemas)
    except Exception as exc:results[f.parent.name]={'exception':type(exc).__name__,'message':str(exc)}
for name in ('budget60','budget600','retry-key'):
    spec=read(D/'attacks'/(name+'.json'))
    results[name]=ref.child_run_id(spec,spec['instances'][0],spec['seeds'][0])
(D/'post-blind-reference.json').write_text(json.dumps(results,indent=2)+'\n')
for name,val in results.items(): print(name,val)
