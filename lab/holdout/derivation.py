"""Pure, version-bound holdout derivation. The caller owns authorization and storage.

Protocol ``lab/holdout-derivation@2``. Everything below is pinned by ``freeze_plan``: the
generator sources, the public screening catalogs, and the bytes of this file and of every
other module that decides which batch a salt yields (``derivation_sources``).

  committed salt  S       32 random bytes; the preregistration publishes sha256(S).
  epoch salt      E(e)    HMAC-SHA256(key=S, msg=JCS(["sapper-lab/holdout/salt-epoch@1", e])),
                          e = 0, 1, ..., max_salt_epochs - 1 (max_salt_epochs is in the plan).
  derived seed            int.from_bytes(HMAC-SHA256(key=E(e),
                              msg=JCS(["sapper-lab/holdout/derived-seed@1", plan_digest,
                                       config_key, replicate]))[:6], "big")
  instance                generate_instance_v1(spec, cfg, derived_seed, namespace="holdout",
                                               salt=E(e).hex())
                          i.e. secret_salt = E(e).hex() in holdout_spec's substream formula.

Screening (``lab/holdout-screen@2``). The spec's checks are anti-leakage checks against
``screen_against_partitions`` (the public partitions). An epoch is rejected when a member
shares any signature with a public instance (exact digest, job relabelling, structural
multiset, same-parent skeleton, one-job perturbation or a parent random stream), reason
``screen_collision``. Two independent holdout draws that merely share a skeleton are not
leakage (seats have seen neither) and do not reject. Only a member that is the same
scheduling problem as an earlier member of the same epoch (exact or job-relabelled
duplicate) rejects it, reason ``duplicate_member``: a batch's members must be distinct.

``on_collision_action = reject_batch_and_increment_salt_epoch_before_unblinding``: a rejected
epoch is discarded before any member is stored or registered, and epoch e+1 is drawn from the
same committed salt. No new approval is needed: the policy and ``max_salt_epochs`` are part of
the preregistered plan. When every epoch is rejected the study is permanently rejected
(``EpochsExhausted``). The accepted manifest lists every rejected epoch, so a verifier holding
S replays the rejections and the accepted epoch.

This module must keep using absolute imports only: its own bytes are a pin.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

import lab.dataset.verify as _dataset_verify
from lab.dataset.verify import pinned
from packages.scheduling.generator.core import make_ding_m0_rules
from packages.scheduling.generator.diagnostics import job_isomorphism_hash, structural_multiset_hash
from packages.scheduling.generator.spec import InstanceConfig, canonical_digest, canonical_jcs
from packages.scheduling.generator.spec_v1 import GeneratorSpecV1, build_holdout_spec_v1
from packages.scheduling.generator.v1_partitions import generate_instance_v1

ROOT = Path(__file__).resolve().parents[2]
GEN = ROOT / "packages/scheduling/generator"
HOLD = GEN / "v1/holdout"
PLAN = "lab/holdout-plan@2"
BATCH = "lab/holdout-batch@2"
PROTOCOL = "lab/holdout-derivation@2"
SCREEN = "lab/holdout-screen@2"
SEED_DOMAIN = "sapper-lab/holdout/derived-seed@1"
EPOCH_DOMAIN = "sapper-lab/holdout/salt-epoch@1"
RULES = {"ding-m0-" + timing.replace("_", "-") + "-" + unload.replace("_", "-"): (timing, unload)
         for timing in ("per_trip", "per_unit_at_batch") for unload in ("none", "trip_to_supply")}
PUBLIC = ("v1/dev", "v1/stress_dev/balance_capacity_conflict",
          "v1/stress_dev/staggered_batch_arrival", "sample_54")
GENERATOR_FILES = ("__init__.py", "core.py", "rng.py", "spec.py", "spec_v1.py", "v1_partitions.py",
                   "diagnostics.py")
PLAN_FIELDS = {"schema", "rules_id", "strata"}
OPTIONAL_FIELDS = {"max_salt_epochs"}
DEFAULT_MAX_SALT_EPOCHS = 8
MAX_SALT_EPOCHS = 64
# Within one epoch only a repeated scheduling problem rejects; see the module docstring.
DUPLICATE_KINDS = frozenset({"exact", "job_isomorphism"})


class DerivationError(ValueError):
    """A derivation precondition failed. Messages never contain salts or hidden identifiers."""


class CollisionError(DerivationError):
    """One salt epoch was rejected by screening. Carries only the reason and signature kinds."""

    def __init__(self, reason, kinds):
        self.reason, self.kinds = reason, sorted(kinds)
        super().__init__(f"holdout batch rejected: {reason}: " + ", ".join(self.kinds))


class EpochsExhausted(CollisionError):
    """Every preregistered salt epoch was rejected; the study is permanently rejected."""

    def __init__(self, rejections):
        self.rejections = rejections
        DerivationError.__init__(self, f"all {len(rejections)} preregistered salt epochs were rejected")
        self.reason, self.kinds = "salt_epochs_exhausted", []


def _sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def derivation_sources():
    """The code, outside the pinned generator, that decides which batch a salt yields."""
    return {"lab/holdout/derivation.py": _sha(Path(__file__).read_bytes()),
            "lab/dataset/verify.py": _sha(Path(_dataset_verify.__file__).read_bytes())}


def pilot_plan():
    """The task's nine-case mock uses one draw per n=6 stratum."""
    return {"schema": PLAN, "rules_id": "ding-m0-per-unit-at-batch-none",
            "strata": [{"n": 6, "m": m, "L": loops, "count": 1}
                       for m in (3, 6, 10) for loops in (1, 2, 5)]}


def freeze_plan(plan):
    """Normalize stratum order, pin the exact public inputs and code, and verify existing pins on replay."""
    if (not isinstance(plan, dict) or not PLAN_FIELDS <= plan.keys() or plan["schema"] != PLAN):
        raise DerivationError("invalid holdout plan")
    hraw = (HOLD / "holdout_spec.json").read_bytes()
    spec = json.loads(hraw)
    gen = json.loads((HOLD / "generator_spec.json").read_bytes())
    if (canonical_digest(gen) != spec["generator_spec_digest"]
            or build_holdout_spec_v1(GeneratorSpecV1.from_dict(gen)) != spec
            or gen["transport"]["scope"] != "per_instance"
            or spec["anti_leakage_requirements"]["on_collision_action"] !=
            "reject_batch_and_increment_salt_epoch_before_unblinding"
            or spec["anti_leakage_requirements"]["screen_against_partitions"] !=
            [str((GEN / p).relative_to(ROOT)) for p in PUBLIC]):
        raise DerivationError("unexpected holdout generator or screening specification")
    rule_id = plan["rules_id"]
    if not isinstance(rule_id, str) or rule_id not in RULES:
        raise DerivationError("unknown holdout rules")
    epochs = plan.get("max_salt_epochs", DEFAULT_MAX_SALT_EPOCHS)
    if type(epochs) is not int or not 1 <= epochs <= MAX_SALT_EPOCHS:
        raise DerivationError(f"max_salt_epochs must be an integer in 1..{MAX_SALT_EPOCHS}")
    allowed = {(v["n"], v["m"], v["L"]) for v in spec["strata"]}
    strata = plan["strata"]
    if not isinstance(strata, list) or not strata:
        raise DerivationError("select at least one holdout stratum")
    counts = {}
    for row in strata:
        if not isinstance(row, dict) or set(row) != {"n", "m", "L", "count"} or any(type(x) is not int for x in row.values()):
            raise DerivationError("each stratum requires integer n, m, L, count")
        key = row["n"], row["m"], row["L"]
        if key not in allowed or key in counts or not 1 <= row["count"] <= 2**53 - 1:
            raise DerivationError("unknown or duplicate stratum, or invalid replicate count")
        counts[key] = row["count"]
    frozen = {
        "schema": PLAN, "rules_id": rule_id,
        "strata": [{"n": n, "m": m, "L": loops, "count": counts[(n, m, loops)]} for n, m, loops in sorted(counts)],
        "max_salt_epochs": epochs,
        "holdout_spec": _sha(hraw), "generator_spec": spec["generator_spec_digest"],
        "generator_sources": {p: _sha((GEN / p).read_bytes()) for p in GENERATOR_FILES},
        "derivation_sources": derivation_sources(),
        "screen_catalogs": {p: _sha((GEN / p / "catalog.json").read_bytes()) for p in PUBLIC},
        "derivation_protocol": PROTOCOL, "derived_seed_domain": SEED_DOMAIN,
        "salt_epoch_domain": EPOCH_DOMAIN, "screen_policy": SCREEN,
    }
    if not set(plan) <= PLAN_FIELDS | OPTIONAL_FIELDS and plan != frozen:
        raise DerivationError("holdout plan fields or pinned public inputs or code differ")
    return frozen


def epoch_salt(salt, epoch):
    """E(e): the per-epoch secret, domain-separated from the committed salt."""
    if type(salt) is not bytes or len(salt) != 32:
        raise DerivationError("expected exactly 32 salt bytes")
    if type(epoch) is not int or not 0 <= epoch < MAX_SALT_EPOCHS:
        raise DerivationError("invalid salt epoch")
    return hmac.digest(salt, canonical_jcs([EPOCH_DOMAIN, epoch]), "sha256")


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
        raw = pinned(base, {"path": "catalog.json", "sha256": pins[folder]})
        for entry in json.loads(raw)["entries"]:
            expected = entry["instance_digest"]
            path = f"instances/{expected[7:]}.json"
            data = pinned(base, {"path": entry["path"], "sha256": expected}, path)
            if entry["namespace"] == "holdout":
                raise DerivationError("invalid namespace in public comparison catalog")
            signatures.update(_signatures(json.loads(data), entry["substream_seeds_sha256"]))
    return signatures


def _context(frozen_plan, salt):
    if type(salt) is not bytes or len(salt) != 32:
        raise DerivationError("expected exactly 32 salt bytes")
    if freeze_plan(frozen_plan) != frozen_plan:
        raise DerivationError("derive requires a frozen holdout plan whose pins match the current sources")
    spec = GeneratorSpecV1.from_dict(json.loads((HOLD / "generator_spec.json").read_bytes()))
    hspec = json.loads((HOLD / "holdout_spec.json").read_bytes())
    rule_id = frozen_plan["rules_id"]
    timing, unload = RULES[rule_id]
    rules = make_ding_m0_rules(rules_id=rule_id, transport_time=timing, virtual_unload=unload)
    if hspec["compatible_ding_m0_rules_digests"][rule_id] != canonical_digest(rules):
        raise DerivationError("holdout rule digest changed")
    return {"spec": spec, "hspec": hspec, "rules": rules, "plan_digest": canonical_digest(frozen_plan),
            "public": _public_signatures(frozen_plan["screen_catalogs"])}


def _derive_epoch(frozen_plan, ctx, salt, epoch):
    """Draw one epoch. Returns (entries, objects) or raises CollisionError; writes nothing."""
    key = epoch_salt(salt, epoch)
    salt_text = key.hex()
    spec, hspec = ctx["spec"], ctx["hspec"]
    public, members = ctx["public"], set()
    entries, objects = [], {}
    for row in frozen_plan["strata"]:
        cfg = InstanceConfig(row["n"], row["m"], row["L"])
        for replicate in range(row["count"]):
            # The published substream protocol takes a non-negative derived_seed.
            # Here its deterministic mapping is fixed before drawing. A 48-bit
            # unsigned value is also exactly representable as an M0 JSON integer.
            msg = canonical_jcs([SEED_DOMAIN, ctx["plan_digest"], cfg.key, replicate])
            seed = int.from_bytes(hmac.digest(key, msg, "sha256")[:6], "big")
            draw = generate_instance_v1(spec, cfg, seed, namespace="holdout", salt=salt_text)
            # Validate the published domain/namespace formula for all six streams;
            # the generator also returns private provenance, which stays in memory.
            expected_streams = {
                name: hashlib.sha256(f"{hspec['instance_domain']}|holdout|{cfg.key}|{seed}|{name}|{salt_text}".encode()).hexdigest()
                for name in spec.seed_strategy.substreams
            }
            if draw.namespace != "holdout" or draw.provenance["substream_seeds_sha256"] != expected_streams:
                raise DerivationError("holdout generator domain separation failed")
            markers = set(_signatures(draw.instance, draw.provenance["substream_seeds_sha256"]))
            leaked = public & markers
            if leaked:
                raise CollisionError("screen_collision", {kind for kind, _ in leaked})
            repeated = {m for m in markers if m[0] in DUPLICATE_KINDS} & members
            if repeated:
                raise CollisionError("duplicate_member", {kind for kind, _ in repeated})
            members.update(m for m in markers if m[0] in DUPLICATE_KINDS)
            if _sha(draw.raw_bytes) != draw.digest:
                raise DerivationError("generator emitted inconsistent instance bytes")
            objects[draw.digest] = draw.raw_bytes
            entries.append({"index": len(entries), "stratum": cfg.to_dict(), "replicate": replicate,
                            "instance": draw.digest})
    return entries, objects


def derive_batch(frozen_plan, salt):
    """Return (private manifest, digest->canonical instance bytes, rules). No writes.

    Rejected epochs are discarded in order (salt epoch policy); raises EpochsExhausted
    when all ``max_salt_epochs`` epochs are rejected.
    """
    ctx = _context(frozen_plan, salt)
    rejections = []
    for epoch in range(frozen_plan["max_salt_epochs"]):
        try:
            entries, objects = _derive_epoch(frozen_plan, ctx, salt, epoch)
        except CollisionError as exc:
            rejections.append({"salt_epoch": epoch, "reason": exc.reason, "kinds": exc.kinds})
            continue
        manifest = {"schema": BATCH, "namespace": "holdout", "plan": ctx["plan_digest"],
                    "commitment": _sha(salt), "rules": canonical_digest(ctx["rules"]),
                    "salt_epoch": epoch, "rejected_epochs": rejections, "entries": entries}
        return manifest, objects, ctx["rules"]
    raise EpochsExhausted(rejections)
