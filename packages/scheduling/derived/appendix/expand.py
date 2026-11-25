"""Route expansion rule ER-1 for Appendix A (M1-2).

Appendix A's 41-operation route is the q1 = 3 expansion of a lot whose route mixes lot-level operations (done once)
and tube-level operations (done once per tube). ER-1 reads the tube-level blocks off the repetition structure at q=3:

  A  after op 3   (M3:1, M0:0) x q            per-tube operation on M3, back to the buffer after each tube
  B  after op 16  (M4:2, M0:0) x q            per-tube operation on M4, back to the buffer after each tube
  C  after op 24  M5:32, then (M4:2, M5:32) x (q-1)   tubes on M5 one after another, M4 between consecutive tubes

Every other operation (24 of them, including the batch operation on M8) is lot-level and appears once.
Evidence strength: WEAK -- inferred from a single observed q. Other rules fit q=3 equally well (for instance blocks
driven by equipment capacity rather than by tubes); ER-1 is the simplest per-tube reading and is published as an
assumption, not as the authors' rule. The acceptance test: ER-1 at q=3 reproduces the published instance byte for
byte (same canonical digest).
"""
import copy

# (machine, p) template of the lot route with three tube-level placeholders.
TEMPLATE = [("M1", 18), ("M2", 33), ("M0", 0), "A", ("M2", 5), ("M1", 30), ("M0", 0), ("M8", 150), ("M0", 0),
            ("M1", 18), ("M0", 0), "B", ("M2", 11), ("M0", 0), "C", ("M0", 0), ("M6", 50), ("M1", 12), ("M0", 0),
            ("M7", 50), ("M0", 0), ("M1", 6), ("M0", 0), ("M4", 2), ("M0", 0), ("M1", 12), ("M0", 0)]


def block(name, q):
    if q < 1:
        raise ValueError("q must be at least 1")
    if name == "A":
        return [("M3", 1), ("M0", 0)] * q
    if name == "B":
        return [("M4", 2), ("M0", 0)] * q
    if name == "C":
        return [("M5", 32)] + [("M4", 2), ("M5", 32)] * (q - 1)
    raise KeyError(name)


def route_ops(q):
    ops = []
    for step in TEMPLATE:
        ops.extend(block(step, q) if isinstance(step, str) else [step])
    return ops


def job(job_id, q):
    return {"id": job_id, "qty": q,
            "route": [{"id": f"{job_id}.{i}", "machine": m, "p": p} for i, (m, p) in enumerate(route_ops(q), start=1)]}


def instance(base, qs):
    """Appendix A machines, robot and transport matrix; one job per entry of qs (J1, J2, ...)."""
    inst = copy.deepcopy(base)
    inst["jobs"] = [job(f"J{k}", q) for k, q in enumerate(qs, start=1)]
    for m in inst["machines"]:                       # DESIGN §6.2 extra #2: buffer capacity = number of lots n
        if m["kind"] == "buffer":
            m["capacity_lots"] = max(m["capacity_lots"], len(qs))
    return inst
