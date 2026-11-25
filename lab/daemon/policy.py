"""Pure D3 v0.4.1 checks shared by registration, dispatch and ledger replay."""
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator


class ServiceError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


D3 = Path(__file__).resolve().parents[2] / "docs/design/d3"
VERBS = json.loads((D3 / "verbs.json").read_bytes())
SCHEMAS = {"seat": "seat-v2", "card": "task-card-v2", "event": "task-event-v1",
           "adapter": "agent-adapter-v2"}
VALIDATORS = {
    kind: Draft202012Validator(json.loads((D3 / "schemas" / f"{name}.schema.json").read_bytes()))
    for kind, name in SCHEMAS.items()
}


def validate(kind, obj):
    error = next(VALIDATORS[kind].iter_errors(obj), None)
    if error is not None:
        field = ".".join(map(str, error.absolute_path)) or "<root>"
        raise ServiceError("invalid_schema", f"{kind} {field} fails {error.validator}")


def digest(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _adapters():
    adapters = {}
    paths = sorted((D3 / "examples").glob("adapter-*.json"))
    lite = Path(__file__).resolve().parents[1] / "agents/lite/adapter.json"
    if lite.is_file():
        paths.append(lite)
    for path in paths:
        adapter = json.loads(path.read_bytes())
        validate("adapter", adapter)
        adapters[adapter["name"]] = adapter
    return adapters


ADAPTERS = _adapters()
ACCEPT = {"deliverable.read", "task.accept", "task.reject"}


def seat_errors(seat):
    adapter = ADAPTERS.get(seat["adapter"])
    if adapter is None:
        return ["unknown adapter"]
    errors = []
    if seat["side"] == "container" and not (
        "linux_container" in adapter["runtime_compat"] and adapter["gateway_compatible"]
    ):
        errors.append("container seat needs a linux_container, gateway-compatible adapter")
    if seat["side"] == "host_restricted" and "macos_host" not in adapter["runtime_compat"]:
        errors.append("host_restricted seat needs a macos_host adapter")
    if seat["budget"]["tokens"]["enforcement"] == "hard" and adapter["metering"] != "gateway":
        errors.append("hard token budget requires gateway metering")
    return errors


def card_errors(card, seats):
    seat = seats.get(card["seat_id"])
    if seat is None:
        return ["the card names an unknown seat"]
    errors = []
    if seat["role"] != card["role"]:
        errors.append("card role differs from the seat's role")
    if not set(card["allowed_verbs"]).issubset(seat["allowed_verbs"]):
        errors.append("card grants verbs the seat does not hold")
    if card["budget"]["tokens"]["enforcement"] == "hard" and ADAPTERS[seat["adapter"]]["metering"] != "gateway":
        errors.append("hard token budget on a seat without gateway metering")
    if set(card["allowed_verbs"]).isdisjoint(VERBS["receipt_verbs"][card["deliverable"]]):
        errors.append(f"the card cannot produce its deliverable ({card['deliverable']}) receipt")
    return errors


def authorize(seat, verb, card=None, target_task=None):
    if verb not in VERBS["by_role"][seat["role"]] or verb not in seat["allowed_verbs"]:
        return "deny: verb outside role/seat"
    if verb == "task.abandon":
        if card is None or seat["role"] != "pi" or card["issued_by"] != seat["seat_id"]:
            return "deny: task not issued by this seat"
        return "allow (own issuance only)"
    if verb in VERBS["seat_scoped"]:
        return "allow (own projection only)"
    if card is None:
        return "deny: card-scoped verb without a card"
    if (card["seat_id"], card["role"]) != (seat["seat_id"], seat["role"]):
        return "deny: the card is not assigned to this seat"
    if verb not in card["allowed_verbs"]:
        return "deny: verb outside the card"
    if verb in ACCEPT:
        if card["deliverable"] != "acceptance_decision" or target_task is None:
            return "deny: acceptance needs an acceptance card and its target"
        if any(card["target"][k] != target_task[k]
               for k in ("task_id", "revision", "attempt", "receipt", "deliverer_seat")):
            return "deny: the acceptance card targets another task, version or delivery"
        if seat["seat_id"] == target_task["deliverer_seat"]:
            return "deny: the deliverer cannot accept its own delivery"
    return "allow"


RESUMABLE = {"issued", "acknowledged", "in_progress"}
ACTIVE = RESUMABLE | {"blocked", "delivered"}
TRANSITIONS = {
    (None, "issued"): "service",
    ("issued", "acknowledged"): "seat",
    ("acknowledged", "in_progress"): "seat",
    ("in_progress", "delivered"): "service",
    ("delivered", "accepted"): "seat",
    ("delivered", "rejected"): "seat",
}
for state in RESUMABLE:
    TRANSITIONS[state, "blocked"] = TRANSITIONS["blocked", state] = "seat"
for state in ACTIVE:
    TRANSITIONS[state, "budget_exhausted"] = "service"
    TRANSITIONS[state, "abandoned"] = "seat"


def events_errors(events):
    """Check one complete task chain. Call validate('event', event) on input first."""
    errors = []
    previous = None
    resume = None
    requests = set()
    for event in events:
        src, dst = event["from"], event["to"]
        kind = event["actor"]["kind"]
        seq = event["seq"]
        reissue = (previous is not None and src is not None and dst == "issued"
                   and event["attempt"] != previous["attempt"])
        if previous is None:
            if (seq, src, dst, kind) != (1, None, "issued", "service"):
                errors.append("chain must start with service issuing seq 1")
        else:
            if event["task_id"] != previous["task_id"] or seq != previous["seq"] + 1:
                errors.append(f"seq {seq}: task or sequence discontinuity")
            if src != previous["to"]:
                errors.append(f"seq {seq}: stale preceding state")
            if reissue:
                if kind != "service" or src not in ACTIVE | {"budget_exhausted"}:
                    errors.append(f"seq {seq}: forbidden reissue")
                if event["attempt"] != previous["attempt"] + 1 or event["revision"] < previous["revision"]:
                    errors.append(f"seq {seq}: invalid reissue segment")
                if (event["revision"] == previous["revision"]) != (event["card"] == previous["card"]):
                    errors.append(f"seq {seq}: revision and card differ inconsistently")
            elif any(event[key] != previous[key] for key in ("revision", "attempt", "card")):
                errors.append(f"seq {seq}: changed segment without reissue")
        if not reissue and TRANSITIONS.get((src, dst)) != kind:
            errors.append(f"seq {seq}: forbidden transition")
        if dst == "blocked":
            resume = event.get("resume_to")
            if resume != src:
                errors.append(f"seq {seq}: incorrect resume_to")
        if src == "blocked" and dst in RESUMABLE and not reissue and dst != resume:
            errors.append(f"seq {seq}: incorrect restored state")
        key = (event["task_id"], event["revision"], event["attempt"], event["actor"]["id"], event["request_key"])
        if key in requests:
            errors.append(f"seq {seq}: request key reused")
        requests.add(key)
        previous = event
    return errors
