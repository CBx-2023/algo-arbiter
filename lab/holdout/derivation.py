"""Pure, version-bound holdout derivation. The caller owns authorization and storage."""
from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

from packages.scheduling.generator.core import make_ding_m0_rules
from packages.scheduling.generator.diagnostics import job_isomorphism_hash, structural_multiset_hash
from packages.scheduling.generator.spec import InstanceConfig, canonical_digest, canonical_jcs
from packages.scheduling.generator.spec_v1 import GeneratorSpecV1, build_holdout_spec_v1
from packages.scheduling.generator.v1_partitions import generate_instance_v1

ROOT = Path(__file__).resolve().parents[2]
GEN = ROOT / "packages/scheduling/generator"
HOLD = GEN / "v1/holdout"
PLAN = "lab/holdout-plan@1"
SEED_DOMAIN = "sapper-lab/holdout/derived-seed@1"
RULES = {"ding-m0-" + timing.replace("_", "-") + "-" + unload.replace("_", "-"): (timing, unload)
         for timing in ("per_trip", "per_unit_at_batch") for unload in ("none", "trip_to_supply")}
PUBLIC = ("v1/dev", "v1/stress_dev/balance_capacity_conflict",
          "v1/stress_dev/staggered_batch_arrival", "sample_54")
GENERATOR_FILES = ("core.py", "rng.py", "spec.py", "spec_v1.py", "v1_partitions.py", "diagnostics.py")
PLAN_FIELDS = {"schema", "rules_id", "strata"}


class CollisionError(ValueError):
    """A whole committed batch was rejected. No secret or object ID in its message."""


def _sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def pilot_plan():
    """The task's nine-case mock uses one draw per n=6 stratum."""
    return {"schema": PLAN, "rules_id": "ding-m0-per-unit-at-batch-none",
            "strata": [{"n": 6, "m": m, "L": loops, "count": 1}
                       for m in (3, 6, 10) for loops in (1, 2, 5)]}


def freeze_plan(plan):
    """Normalize stratum order, pin the exact public inputs, and verify existing pins on replay."""
    if not isinstance(plan, dict) or not PLAN_FIELDS <= plan.keys() or plan["schema"] != PLAN:
        raise ValueError("invalid holdout plan")
    hraw = (HOLD / "holdout_spec.json").read_bytes()
    spec = json.loads(hraw)
    gen = json.loads((HOLD / "generator_spec.json").read_bytes())
    if (build_holdout_spec_v1(GeneratorSpecV1.from_dict(gen)) != spec
            or gen["transport"]["scope"] != "per_instance"
            or spec["anti_leakage_requirements"]["screen_against_partitions"] !=
            [str((GEN / p).relative_to(ROOT)) for p in PUBLIC]):
        raise ValueError("unexpected holdout generator or screening specification")
    rule_id = plan["rules_id"]
    if not isinstance(rule_id, str) or rule_id not in RULES:
        raise ValueError("unknown holdout rules")
    allowed = {(v["n"], v["m"], v["L"]) for v in spec["strata"]}
    strata = plan["strata"]
    if not isinstance(strata, list) or not strata:
        raise ValueError("select at least one holdout stratum")
    counts = {}
    for row in strata:
        if not isinstance(row, dict) or set(row) != {"n", "m", "L", "count"} or any(type(x) is not int for x in row.values()):
            raise ValueError("each stratum requires integer n, m, L, count")
        key = row["n"], row["m"], row["L"]
        if key not in allowed or key in counts or not 1 <= row["count"] <= 2**53 - 1:
            raise ValueError("unknown or duplicate stratum, or invalid replicate count")
        counts[key] = row["count"]
    frozen = {
        "schema": PLAN, "rules_id": rule_id,
        "strata": [{"n": n, "m": m, "L": loops, "count": counts[(n, m, loops)]} for n, m, loops in sorted(counts)],
        "holdout_spec": _sha(hraw), "generator_spec": spec["generator_spec_digest"],
        "generator_sources": {p: _sha((GEN / p).read_bytes()) for p in GENERATOR_FILES},
        "screen_catalogs": {p: _sha((GEN / p / "catalog.json").read_bytes()) for p in PUBLIC},
        "derived_seed_domain": SEED_DOMAIN, "screen_policy": "lab/holdout-screen@1",
    }
    if set(plan) != PLAN_FIELDS and plan != frozen:
        raise ValueError("holdout plan fields or pinned public inputs differ")
    return frozen


def _signatures(instance, stream_seeds):
    """Detect exact/isomorphic copies, structural collisions, and same-parent perturbations."""
    jobs = instance["jobs"]
    # Shared route/quantity skeleton after arbitrary job permutation, ignoring all
    # processing/transport times and capacity/layout. Covers timing-only siblings.
    shape = [(m["id"], m["kind"]) for m in instance["machines"]]
    skeleton = sorted((j["qty"], [op["machine"] for op in j["route"]]) for j in jobs)
    yield "parent_skeleton", canonical_digest([shape, skeleton])
    # Changing one whole job also leaves a signature when all other job bytes
    # (without their IDs), machine shape and transport stay fixed.
    job_hashes = sorted(canonical_digest([j["qty"], [[op["machine"], op["p"]] for op in j["route"]]]) for j in jobs)
    transport = canonical_digest([shape, instance["transport"]])
    for i in range(len(jobs)):
        yield "parent_one_job", canonical_digest([transport, job_hashes[:i] + job_hashes[i + 1:]])
    # Reusing any parent random stream is direct lineage evidence even if the
    # physical perturbation changed all job timings. No parent seed is written to the manifest.
    for value in stream_seeds.values():
        yield "shared_random_stream", value
    yield "exact", canonical_digest(instance)
    yield "job_isomorphism", job_isomorphism_hash(instance)
    yield "structural_multiset", structural_multiset_hash(instance)


def _public_signatures(pins):
    signatures = set()
    for folder in PUBLIC:
        base = GEN / folder
        raw = (base / "catalog.json").read_bytes()
        if _sha(raw) != pins[folder]:
            raise ValueError("public comparison catalog changed")
        for entry in json.loads(raw)["entries"]:
            expected = entry["instance_digest"]
            path = f"instances/{expected[7:]}.json"
            if (entry["path"] != path or not expected.startswith("sha256:") or len(expected) != 71
                    or any(c not in "0123456789abcdef" for c in expected[7:])):
                raise ValueError("unexpected public instance reference")
            data = (base / path).read_bytes()
            if _sha(data) != expected or entry["namespace"] == "holdout":
                raise ValueError("invalid public comparison instance")
            signatures.update(_signatures(json.loads(data), entry["substream_seeds_sha256"]))
    return signatures


def derive_batch(frozen_plan, salt):
    """Return (private manifest, digest->canonical instance bytes, rules). No writes or rerolls."""
    if type(salt) is not bytes or len(salt) != 32:
        raise ValueError("expected exactly 32 salt bytes")
    if freeze_plan(frozen_plan) != frozen_plan:
        raise ValueError("derive requires a frozen holdout plan")
    spec = GeneratorSpecV1.from_dict(json.loads((HOLD / "generator_spec.json").read_bytes()))
    hspec = json.loads((HOLD / "holdout_spec.json").read_bytes())
    rule_id = frozen_plan["rules_id"]
    timing, unload = RULES[rule_id]
    rules = make_ding_m0_rules(rules_id=rule_id, transport_time=timing, virtual_unload=unload)
    rule_digest = canonical_digest(rules)
    if hspec["compatible_ding_m0_rules_digests"][rule_id] != rule_digest:
        raise ValueError("holdout rule digest changed")
    plan_digest = canonical_digest(frozen_plan)
    seen = _public_signatures(frozen_plan["screen_catalogs"])
    salt_text = salt.hex()
    entries, objects = [], {}
    for row in frozen_plan["strata"]:
        cfg = InstanceConfig(row["n"], row["m"], row["L"])
        for replicate in range(row["count"]):
            # The published substream protocol takes a non-negative derived_seed.
            # Here its deterministic mapping is fixed before drawing. A 48-bit
            # unsigned value is also exactly representable as an M0 JSON integer.
            msg = canonical_jcs([SEED_DOMAIN, plan_digest, cfg.key, replicate])
            seed = int.from_bytes(hmac.digest(salt, msg, "sha256")[:6], "big")
            draw = generate_instance_v1(spec, cfg, seed, namespace="holdout", salt=salt_text)
            # Validate the published domain/namespace formula for all six streams;
            # the generator also returns private provenance, which stays in memory.
            expected_streams = {
                name: hashlib.sha256(f"{hspec['instance_domain']}|holdout|{cfg.key}|{seed}|{name}|{salt_text}".encode()).hexdigest()
                for name in spec.seed_strategy.substreams
            }
            if draw.namespace != "holdout" or draw.provenance["substream_seeds_sha256"] != expected_streams:
                raise ValueError("holdout generator domain separation failed")
            markers = set(_signatures(draw.instance, draw.provenance["substream_seeds_sha256"]))
            overlap = seen & markers
            if overlap:
                raise CollisionError("holdout batch rejected: " + ", ".join(sorted({kind for kind, _ in overlap})))
            seen.update(markers)
            if _sha(draw.raw_bytes) != draw.digest:
                raise ValueError("generator emitted inconsistent instance bytes")
            objects[draw.digest] = draw.raw_bytes
            entries.append({"index": len(entries), "stratum": cfg.to_dict(), "replicate": replicate,
                            "instance": draw.digest})
    manifest = {"schema": "lab/holdout-batch@1", "namespace": "holdout", "plan": plan_digest,
                "commitment": _sha(salt), "rules": rule_digest, "entries": entries}
    return manifest, objects, rules
