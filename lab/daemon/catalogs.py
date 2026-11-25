"""Public projections and input resolution for the same allowlisted development catalogs."""
import json
from pathlib import Path

from lab.dataset.verify import pinned, sha
from .policy import ServiceError

PACKAGE = Path(__file__).resolve().parents[2] / "packages/scheduling"
GEN_DEV = PACKAGE / "generator/v1/dev"
GEN_CATALOG = "sha256:53b958d5dfcec4545857097c6a413d45115cfbd58096ad5e2d39ff3a8a31839b"
GEN_RULE = "ding-m0-per-unit-at-batch-none"


def _catalog(catalog):
    tiny = json.loads((PACKAGE / "releases.lock.json").read_bytes())["releases"]["tiny-v1.1"]["catalog"]
    if catalog == tiny["sha256"]:
        return pinned(PACKAGE, tiny, "releases/tiny-v1.1/catalog.json")
    if catalog == GEN_CATALOG:
        return pinned(GEN_DEV, {"path": "catalog.json", "sha256": GEN_CATALOG})
    return None


def _members(catalog, raw):
    document = json.loads(raw)
    for item in document["entries"]:
        if catalog == GEN_CATALOG and item["namespace"] == "dev":
            yield ({"name": f"{item['stratum_key']}/s{item['seed']}", "instance": item["instance_digest"],
                    "rules": document["compatible_ding_m0_rules_digests"][GEN_RULE]}, item)
        elif catalog != GEN_CATALOG and item["partition"] == "tiny":
            yield ({"name": item["name"], "instance": item["instance"]["sha256"],
                    "rules": item["rules"]["sha256"]}, item)


def visible_catalogs(inputs):
    catalogs = []
    for catalog in dict.fromkeys(item["digest"] for item in inputs if item["kind"] == "dataset"):
        raw = _catalog(catalog)
        if raw is not None:
            catalogs.append({"catalog": catalog, "instances": [entry for entry, _ in _members(catalog, raw)]})
    return catalogs


def input_bytes(catalog, instance):
    raw = _catalog(catalog)
    if raw is not None:
        for entry, item in _members(catalog, raw):
            if entry["instance"] != instance:
                continue
            if catalog != GEN_CATALOG:
                return raw, pinned(PACKAGE, item["instance"]), pinned(PACKAGE, item["rules"])
            from packages.scheduling.generator.core import make_ding_m0_rules
            instance_raw = pinned(GEN_DEV, {"path": item["path"], "sha256": instance},
                                  f"instances/{instance[7:]}.json")
            rules = make_ding_m0_rules(rules_id=GEN_RULE, transport_time="per_unit_at_batch")
            encoded = json.dumps(rules, sort_keys=True, separators=(",", ":")).encode()
            if sha(encoded) != entry["rules"]:
                raise RuntimeError("approved development rules digest mismatch")
            return raw, instance_raw, encoded
    raise ServiceError("denied", "instance is not in the approved development catalog")
