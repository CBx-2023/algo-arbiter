"""Negative schema tests for schema-v2. Run after build_examples.py:  <python-with-jsonschema> -I negative_tests.py
Every mutated document must be REJECTED by its schema; exits non-zero otherwise."""
import copy, glob, json, sys
from pathlib import Path
from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
V = {}
for f in glob.glob(str(HERE / "schemas" / "*.json")):
    s = json.load(open(f)); V[s["$id"]] = Draft202012Validator(s)
sch, rul, ins, ver = (V["urn:sapper-lab:fsp-bpm-lb-t:schedule:2"], V["urn:sapper-lab:fsp-bpm-lb-t:rules:2"],
                      V["urn:sapper-lab:fsp-bpm-lb-t:instance:2"], V["urn:sapper-lab:lab:verdict:2"])
EX = HERE / "examples"
S = json.load(open(EX / "g11-trip/schedule.json")); R = json.load(open(EX / "g11-trip/rules.json"))
I = json.load(open(EX / "g11-trip/instance.json")); VV = json.load(open(EX / "runtime-samples/verdict.json"))

def mut(doc, f):
    d = copy.deepcopy(doc); f(d); return d
CASES = [
    ("schedule with v1 'provenance' field", sch, mut(S, lambda d: d.__setitem__("provenance", "solver"))),
    ("route transport without op link", sch, mut(S, lambda d: d["transports"][0].pop("op"))),
    ("negative tick", sch, mut(S, lambda d: d["transports"][0].__setitem__("start", -1))),
    ("unknown transport purpose", sch, mut(S, lambda d: d["transports"][0].__setitem__("purpose", "reroute"))),
    ("duplicate batch member", sch, mut(S, lambda d: d["batches"][0].__setitem__("ops", ["J1.1", "J1.1"]))),
    ("rules: legacy enum name", rul, mut(R, lambda d: d.__setitem__("transport_time", "enter_exit_bpm_by_units"))),
    ("rules: co_loading (unsupported in ding-m0)", rul, mut(R, lambda d: d.__setitem__("co_loading", True))),
    ("rules: unknown unload mode", rul, mut(R, lambda d: d["batch"]["virtual"].__setitem__("unload", "maybe"))),
    ("instance: v1 'balance' field on batch machine", ins, mut(I, lambda d: d["machines"][2].__setitem__("balance", "even"))),
    ("instance: buffer without numeric capacity", ins, mut(I, lambda d: d["machines"][0].pop("capacity_lots"))),
    ("verdict: valid but objective null + violations", ver, mut(VV, lambda d: d.__setitem__("status", "valid"))),
    ("verdict: untyped string refs", ver, mut(VV, lambda d: d["violations"][0].__setitem__("refs", ["T2", "T3"]))),
]
fail = 0
for name, v, doc in CASES:
    rejected = any(True for _ in v.iter_errors(doc))
    fail += not rejected
    print(f"{'REJECTED' if rejected else 'ACCEPTED (BAD)'}  {name}")
vec = json.load(open(EX / "canon-vectors.json"))
same = vec[0]["sha256"] == vec[1]["sha256"]
print("key-reordered inputs share one canonical digest:", same)
sys.exit(1 if fail or not same else 0)
