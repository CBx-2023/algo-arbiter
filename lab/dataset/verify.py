"""Read-only release verification. The caller supplies a trusted, independently pinned lock."""
import hashlib
import json
import re
import runpy
from pathlib import Path, PurePosixPath

from jsonschema import Draft202012Validator

BASELINE = Path(__file__).resolve().parents[2] / "spec" / "schema-v3"
SCHEMAS = ("catalog-v1", "refs-lock-v1", "reference-v1")
BASELINE_FILES = {"ding_m0_ref.py", *(f"schemas/{kind}.schema.json" for kind in
                                      ("instance-v3", "rules-v3", "schedule-v3", "expect-v2"))}


class DatasetError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise DatasetError(message)


def sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def file_bytes(path):
    try:
        return path.read_bytes()
    except OSError as exc:
        raise DatasetError(f"{path}: {exc.strerror}") from exc


def parse(raw, label):
    def check_keys(pairs):
        require(len(dict(pairs)) == len(pairs), f"{label}: duplicate key")
        return dict(pairs)
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=check_keys)
    except (ValueError, UnicodeError) as exc:
        raise DatasetError(f"{label}: invalid JSON: {exc}") from exc


def pinned(root, descriptor, expected_path=None):
    require(isinstance(descriptor, dict) and set(descriptor) == {"path", "sha256"},
            f"{root}: invalid file descriptor {descriptor!r}")
    path = descriptor["path"]
    require(isinstance(path, str) and path and not PurePosixPath(path).is_absolute()
            and ".." not in PurePosixPath(path).parts and str(PurePosixPath(path)) == path,
            f"invalid package-relative path: {path!r}")
    if expected_path is not None:
        require(path == expected_path, f"{path}: expected path {expected_path}")
    actual = root / path
    require(actual.resolve().is_relative_to(root), f"{path}: file outside package")
    raw = file_bytes(actual)
    require(sha(raw) == descriptor["sha256"], f"{path}: SHA-256 mismatch")
    return raw


def conforms(schema, obj, label):
    problem = next(schema.iter_errors(obj), None)
    if problem:
        raise DatasetError(f"{label}: {problem.json_path}: {problem.message}")



def _first_difference(want, got, path=""):
    """Human-readable path of the first difference, naming catalog entries by their `name`."""
    if isinstance(want, dict) and isinstance(got, dict):
        for k in sorted(set(want) | set(got)):
            if want.get(k) != got.get(k):
                return _first_difference(want.get(k), got.get(k), f"{path}.{k}" if path else k)
    if isinstance(want, list) and isinstance(got, list):
        for i, (a, b) in enumerate(zip(want, got)):
            if a != b:
                label = a.get("name") if isinstance(a, dict) and a.get("name") else (b.get("name") if isinstance(b, dict) and b.get("name") else i)
                return _first_difference(a, b, f"{path}[{label}]")
        if len(want) != len(got):
            return f"{path} (length {len(want)} vs {len(got)})"
    return path or "<root>"

def verify(release, lock_file):
    lock = parse(file_bytes(lock_file), lock_file)
    require(isinstance(lock, dict) and lock.get("schema") == "lab/dataset-lock@1",
            f"{lock_file}: invalid release lock")
    require(isinstance(lock.get("releases"), dict), f"{lock_file}: missing releases")
    # Accept a release directory, or a bare release label next to its supplied lock.
    if release.parent == Path(".") and not release.is_dir():
        release = lock_file.resolve().parent / "releases" / release
    release = release.resolve()
    name = release.name
    root = release.parent.parent
    require(release.parent.name == "releases" and name in lock["releases"],
            f"{release}: no locked release named {name}")
    release_lock = lock["releases"][name]
    base_fields = {"catalog", "datasheet", "refs"}
    require(isinstance(release_lock, dict) and set(release_lock) in
            (base_fields, base_fields | {"source_release", "reference_schema"}),
            f"{name}: invalid release descriptors")
    prefix = f"releases/{name}/"
    pinned(root, release_lock["datasheet"], prefix + "DATASHEET.md")
    require(set(lock.get("schemas", {})) == set(SCHEMAS), f"{name}: missing dataset schemas")
    validators = {}
    for kind in SCHEMAS:
        path = f"schemas/{kind}.schema.json"
        schema = parse(pinned(root, lock["schemas"][kind], path), path)
        validators[kind] = Draft202012Validator(schema)
    require(set(lock.get("baseline", {})) == BASELINE_FILES, f"{name}: wrong frozen baseline manifest")
    for path, expected in lock["baseline"].items():
        require(sha(file_bytes(BASELINE / path)) == expected, f"{path}: frozen baseline mismatch")
    ref = runpy.run_path(str(BASELINE / "ding_m0_ref.py"))
    frozen = ref["load_validators"](BASELINE / "schemas")

    certified = "source_release" in release_lock
    if certified:
        descriptor = release_lock["reference_schema"]
        schema = parse(pinned(root, descriptor, "schemas/reference-v2.schema.json"), descriptor["path"])
        validators["reference-v2"] = Draft202012Validator(schema)

    def document(d, path=None):
        raw = pinned(root, d, path)
        try:
            return ref["strict_loads"](raw)
        except ValueError as exc:
            raise DatasetError(f"{d['path']}: {exc}") from exc

    catalog = document(release_lock["catalog"], prefix + "catalog.json")
    refs = document(release_lock["refs"], prefix + "refs.lock.json")
    for kind, obj in [("catalog-v1", catalog), ("refs-lock-v1", refs)]:
        conforms(validators[kind], obj, kind)
        require(obj["release"] == name, f"{kind}: release {obj['release']!r} does not match {name!r}")
    source_name = release_lock.get("source_release", name)
    if certified:
        require(isinstance(source_name, str) and source_name != name and source_name in lock["releases"],
                f"{name}: unknown source release {source_name!r}")
        source_catalog = document(lock["releases"][source_name]["catalog"], f"releases/{source_name}/catalog.json")
        require(source_catalog["release"] == source_name, f"{name}: source catalog is not release {source_name!r}")
        if catalog != dict(source_catalog, release=name):
            require(False, f"{name}: reference-only release must retain the source catalog inputs and fixtures; "
                           f"first difference at {_first_difference(dict(source_catalog, release=name), catalog)}")
    generator = document(catalog["generator"])
    require(isinstance(generator, dict) and generator.get("schema") == "lab/hand-authored@1"
            and generator.get("revision") == source_name, f"{catalog['generator']['path']}: invalid manual source revision")
    reference_map = {}
    for row in refs["references"]:
        key = (row["instance"], row["rules"])
        require(key not in reference_map, f"duplicate reference for {key}")
        reference_map[key] = row["reference"]

    seen_pairs = set()
    seen_names = set()
    valid_count = invalid_count = 0
    for row in catalog["entries"]:
        label = row["name"]
        require(re.fullmatch("[a-z0-9][a-z0-9-]*", label) and label not in seen_names,
                f"{label}: invalid or duplicate case name")
        seen_names.add(label)
        ident, rid = row["instance"]["sha256"], row["rules"]["sha256"]
        pair = (ident, rid)
        require(pair not in seen_pairs, f"{label}: duplicate (instance, rules) pair")
        seen_pairs.add(pair)
        instance = document(row["instance"], f"objects/sha256/{ident[7:]}.json")
        rules = document(row["rules"])
        require(ident == ref["digest"](instance) and rid == ref["digest"](rules),
                f"{label}: instance and rules must use canonical JSON")
        errors = ref["register"](instance, rules, frozen)
        require(not errors, f"{label}: registration failed: {errors}")
        lengths = [len(job["route"]) for job in instance["jobs"]]
        require(row["stratum"] == {"jobs": len(lengths), "ops_per_job": lengths},
                f"{label}: incorrect stratum")
        require(pair in reference_map, f"{label}: missing reference for {ident} / {rid}")
        base = f"refs/{ident[7:]}/{rid[7:]}"
        relative_ref = f"{base}/{name}/reference.json" if certified else f"{base}/reference.json"
        reference = document(reference_map[pair], relative_ref)
        conforms(validators["reference-v2" if certified else "reference-v1"], reference, relative_ref)
        require((reference["instance"], reference["rules"]) == pair,
                f"{relative_ref}: reference belongs to another instance or rules")
        if certified:
            from .optimal import verify_optimal
            verify_optimal(root, relative_ref, label, instance, rules, reference, ref, frozen)
        else:
            require(reference["optimal"] is None and reference["bks"] is None
                    and not reference["lower_bounds"] and reference["paper_reported"] is None,
                    f"{relative_ref}: unverified reference evidence is not supported in tiny-v1")
        fixtures = row["fixtures"]
        require(sorted(f["kind"] for f in fixtures) == ["invalid", "valid"],
                f"{label}: tiny-v1 needs one valid and one invalid fixture")
        for fixture in fixtures:
            kind = fixture["kind"]
            stem = f"fixtures/golden/{label}/{kind}"
            schedule = pinned(root, fixture["schedule"], stem + ".schedule.json")
            expected = document(fixture["expect"], stem + ".expect.json")
            conforms(frozen["lab/expect@2"], expected, stem + ".expect.json")
            verdict = ref["judge"](instance, rules, schedule, frozen)
            require(expected["stage"] == "judge", f"{stem}: expected a judge-stage result")
            for field in ("status", "objective", "objective_matches_claim"):
                require(expected[field] == verdict[field], f"{stem}: {field} differs from frozen verdict")
            def normalize(items):
                return sorted(ref["jcs"]({k:v for k,v in item.items() if k != "message"}) for item in items)
            require(normalize(expected["violations_exact"]) == normalize(verdict["violations"]),
                    f"{stem}: violations differ from frozen verdict")
            if kind == "valid":
                upper = reference["feasible_upper"]
                require(verdict["status"] == "valid" and verdict["objective_matches_claim"]
                        and upper == {"objective": verdict["objective"], "schedule": fixture["schedule"]["sha256"]},
                        f"{relative_ref}: upper bound does not match feasible witness")
                valid_count += 1
            else:
                require(verdict["status"] in ("infeasible", "invalid_format"),
                        f"{stem}: negative fixture was not rejected")
                invalid_count += 1
    require(seen_pairs == reference_map.keys(), f"{name}/refs.lock.json: orphan reference")
    return len(seen_names), valid_count, invalid_count
