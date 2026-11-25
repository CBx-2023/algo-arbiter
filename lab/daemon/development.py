"""Durable admission and settlement of seat-scoped development operations."""
import asyncio
import json
import math
import time

from lab.ledger import IntegrityError
from .artifacts import report_payload, snapshot
from .checks import coverage, evaluate, verified_run
from .policy import ServiceError, digest
from .workflow import COORDS, SERVICE, coords, fields

METERS = ("cpu_seconds", "wall_seconds")


def check_fields(params, required, optional):
    if not set(required) <= params.keys() <= set(required) | set(optional):
        missing = sorted(set(required) - params.keys())
        extra = sorted(params.keys() - set(required) - set(optional))
        raise ServiceError("invalid_request", f"missing fields: {missing}; unexpected fields: {extra}")


def positive(value):
    return type(value) is int and 1 <= value <= 2**53 - 1


class Development:
    def __init__(self, tasks):
        self.tasks = tasks
        self.ledger = tasks.ledger
        self.root = self.ledger.root.parent / "dev-runs"
        self.jobs = {r["dev_run_id"]: r for r in self.ledger.records("dev-admissions")}
        self.outcomes = {r["dev_run_id"]: r for r in self.ledger.records("dev-outcomes")}
        self.requests = {tuple(r["key"]): r for r in self.ledger.records("dev-requests")}
        for rid, job in self.jobs.items():
            request = self.requests.get(tuple(job["key"]))
            if not request or request["receipt"] != {"dev_run_id": rid}:
                raise IntegrityError("development admission and receipt disagree")
        if self.outcomes.keys() - self.jobs.keys():
            raise IntegrityError("development outcome without an admission")
        self.reconciling = self.jobs.keys() - self.outcomes.keys()
        self.workers = {}
        self.executing = set()
        self.slots = asyncio.Semaphore(4)

    def frozen(self, seat_id):
        return any(chain[-1]["to"] == "budget_exhausted" and
                   self.tasks.current_card(chain[-1])["seat_id"] == seat_id
                   for chain in self.tasks.chains.values())

    def ensure_thawed(self, seat_id):
        if self.frozen(seat_id):
            raise ServiceError("budget_exhausted", "seat is frozen pending operator reissue")

    def start(self, stop):
        self.stop = stop
        for rid in self.reconciling:
            self.schedule(rid, recovering=True)

    def schedule(self, rid, recovering=False):
        worker = asyncio.create_task(self.run(self.jobs[rid], recovering), name=rid)
        self.workers[rid] = worker
        worker.add_done_callback(self.finished)

    def finished(self, worker):
        self.workers.pop(worker.get_name(), None)
        self.executing.discard(worker.get_name())
        if not worker.cancelled() and worker.exception() is not None:
            # Do not serve a projection whose durable publication may be incomplete.
            self.stop()

    async def drain(self):
        if self.workers:
            await asyncio.gather(*list(self.workers.values()))

    async def run(self, job, recovering):
        from .dev_engine import execute
        rid = job["dev_run_id"]
        async with self.slots:
            self.executing.add(rid)
            effective = dict(job)
            seconds_left = (job["deadline_utc_ms"] - time.time_ns() // 1_000_000) // 1000
            if not recovering and seconds_left < 1:
                result = {"status": "failed", "detail": "card deadline before launch", "attempt_started": False,
                          "usage": dict.fromkeys(METERS, 0), "logs": {},
                          "verdict": "infra_failure", "objective": None}
            else:
                if not recovering:
                    effective["wall_seconds"] = min(effective["wall_seconds"], seconds_left)
                try:
                    result = await asyncio.to_thread(execute, self.root / rid, self.ledger,
                                                     effective, recovering=recovering)
                except Exception:
                    if recovering:
                        raise  # require operator repair rather than claiming cleanup
                    result = await asyncio.to_thread(execute, self.root / rid, self.ledger,
                                                     effective, recovering=True)
        charges = {}
        for meter in METERS:
            measured = (result.get("usage") or {}).get(meter)
            charges[meter] = (measured if type(measured) in (float, int) and
                              math.isfinite(measured) and measured >= 0 else job[meter])
        started = result.get("attempt_started") is not False
        outcome = {**result, "dev_run_id": rid, "charged": charges, "charged_dev_runs": int(started)}
        head = self.tasks.head(job["task_id"])
        changes = []
        if started and coords(head) == coords(job) and head["to"] in ("acknowledged", "in_progress", "blocked"):
            card = self.tasks.current_card(head)
            seat = self.tasks.registry.seats[job["seat_id"]]
            for meter in METERS:
                # At settlement, exclude outstanding reservations: only measured
                # or conservatively settled usage can exhaust an actual time budget.
                available = self.available(card, seat, meter, completed_only=True)
                hit_cap = result.get("budget_exhausted") == meter and effective[meter] >= available
                spent_for_freeze = charges[meter]
                if meter == "wall_seconds" and result.get("runner_state") == "completed":
                    # Bill the observed full wall (including confirmation) for
                    # any future admission. Allow a timely natural exit to
                    # finish delivery if only Q..F consumed the final margin.
                    spent_for_freeze = (result.get("usage") or {}).get("wall_to_exit_seconds", spent_for_freeze)
                if spent_for_freeze >= available or hit_cap:
                    changes = self.exhaustion(head, meter, rid)
                    break
        self.tasks.publish(changes, [("dev-outcomes", outcome, rid)])
        self.outcomes[rid] = outcome
        self.reconciling.discard(rid)

    def budget_usage(self, card, seat, meter):
        task_used = seat_used = task_reserved = seat_reserved = 0
        segment_usage = {}
        for rid, job in self.jobs.items():
            if job["seat_id"] != seat["seat_id"]:
                continue
            result = self.outcomes.get(rid)
            if meter == "dev_runs":
                # Admission takes one slot immediately. An authoritative no-start
                # settlement releases it; historical settlements charged one slot.
                if result is not None:
                    used, reserved = result.get("charged_dev_runs", 1), 0
                elif rid in self.reconciling:
                    used, reserved = 0, 1
                else:
                    used, reserved = 1, 0
            elif result is None:
                used, reserved = 0, job[meter]
            else:
                used, reserved = result["charged"][meter], 0
            owner = (job["seat_id"], *coords(job))
            segment_usage[owner] = segment_usage.get(owner, 0) + used + reserved
            seat_used += used
            seat_reserved += reserved
            if coords(job) == coords(card):
                task_used += used
                task_reserved += reserved
        task_limit, seat_limit = card["budget"][meter], seat["budget"][meter]
        own_key = (seat["seat_id"], *coords(card))
        other_pledges = sum(max(0, cap[meter] - segment_usage.get(key, 0))
                            for key, cap in self.tasks.reservations.open_segments().items()
                            if key[0] == seat["seat_id"] and key != own_key)
        remaining = min(task_limit - task_used - task_reserved,
                        seat_limit - seat_used - seat_reserved - other_pledges)
        return {"task_used": task_used, "seat_used": seat_used, "task_reserved": task_reserved,
                "seat_reserved": seat_reserved, "task_limit": task_limit, "seat_limit": seat_limit,
                "other_card_unspent_reservations": other_pledges, "remaining": max(0, remaining)}

    def budget_view(self, card, seat):
        own_ids = [rid for rid, job in self.jobs.items()
                   if coords(job) == coords(card) and job["seat_id"] == seat["seat_id"]]
        return {"budget_usage": {m: self.budget_usage(card, seat, m) for m in ("dev_runs", *METERS)},
                "dev_run_ids": own_ids}

    def available(self, card, seat, meter, completed_only=False):
        summary = self.budget_usage(card, seat, meter)
        if completed_only:
            return min(summary["task_limit"] - summary["task_used"],
                       summary["seat_limit"] - summary["seat_used"])
        return summary["remaining"]

    def exhaustion(self, head, meter, cause):
        key = "budget/" + digest([meter, cause])[7:]
        return [self.tasks.plan(self.tasks.current_card(head), head["card"], "budget_exhausted",
                                SERVICE, SERVICE["id"], key, digest([meter, cause]), reason=meter)]

    def limits(self, card, seat, head, params, key):
        remaining_runs = self.available(card, seat, "dev_runs")
        caps = {}
        for meter in ("dev_runs", *METERS):
            remaining = self.available(card, seat, meter)
            if remaining < 1:
                if self.available(card, seat, meter, completed_only=True) >= 1:
                    raise ServiceError("budget_reserved", "in-flight runs hold the remaining budget")
                self.tasks.publish(self.exhaustion(head, meter, key))
                raise ServiceError("budget_exhausted", meter)
            if meter in METERS:
                default = max(1, math.floor(remaining / remaining_runs))
                caps[meter] = min(params.get(meter, default), math.floor(remaining), 2**53 - 1)
        time_left = (card["deadline_utc_ms"] - time.time_ns() // 1_000_000) // 1000
        if time_left < 1:
            raise ServiceError("expired", "less than one execution second remains")
        caps["wall_seconds"] = min(caps["wall_seconds"], time_left)
        return caps

    def call(self, seat, verb, params, head, card):
        if verb in ("dev.result", "dev.logs"):
            fields(params, (*COORDS, "dev_run_id"))
            rid = params["dev_run_id"]
            job = self.jobs.get(rid) if isinstance(rid, str) else None
            if not job or job["seat_id"] != seat["seat_id"] or coords(job) != coords(card):
                raise ServiceError("denied", "development run unavailable")
            result = self.outcomes.get(rid)
            if result is None:
                return {"dev_run_id": rid, "status": "running" if rid in self.executing else "queued"}
            if verb == "dev.logs":
                return {"dev_run_id": rid, "status": result["status"], "logs": result["logs"]}
            return {k: v for k, v in result.items() if k != "logs"}

        required = (*COORDS, "request_key")
        if verb == "dev.run":
            check_fields(params, (*required, "catalog", "instance", "entry"),
                         ("path", "params", "seed", *METERS))
        elif verb == "freeze":
            check_fields(params, required, ("path",))
        else:
            fields(params, (*required, "content"))
        request_key = params["request_key"]
        if not isinstance(request_key, str) or not 1 <= len(request_key) <= 128:
            raise ServiceError("invalid_request", "bounded request_key required")
        key = (*coords(card), seat["seat_id"], request_key)
        params_hash = digest({"verb": verb, "params": params})
        previous = self.requests.get(key)
        if previous:
            if previous["params"] != params_hash:
                raise ServiceError("conflict", "request key already bound to other parameters")
            return previous["receipt"]
        if key in self.tasks.call_keys:
            raise ServiceError("conflict", "request key already used by a task operation")
        self.tasks.ensure_unexpired(card)
        self.ensure_thawed(seat["seat_id"])
        if head["to"] not in ("acknowledged", "in_progress"):
            raise ServiceError("invalid_transition", "work must have been acknowledged")
        changes = []
        if head["to"] == "acknowledged":
            actor = {"kind": "seat", "id": seat["seat_id"], "generation": seat["generation"]}
            changes.append(self.tasks.plan(card, head["card"], "in_progress", actor, seat["seat_id"],
                                           request_key, params_hash))
        if verb == "dev.run":
            from .dev_engine import resolve_input, validate_run_options
            for meter in METERS:
                if meter in params and not positive(params[meter]):
                    raise ServiceError("invalid_request", "positive integer run caps required")
            inputs = resolve_input(card, params["catalog"], params["instance"])
        else:
            needed = "freeze_receipt" if verb == "freeze" else "report"
            if card["deliverable"] != needed:
                raise ServiceError("invalid_deliverable", "card requires another delivery type")
        if verb == "freeze" and any(coords(job) == coords(card) and rid not in self.outcomes
                                    for rid, job in self.jobs.items()):
            raise ServiceError("runs_pending", "development runs are still pending on this task segment")
        if verb in ("dev.run", "freeze"):
            owner = self.tasks.registry.credentials[seat["seat_id"]]["owner_uid"]
            bundle = snapshot(self.ledger, seat, params.get("path", "."), owner_uid=owner)
        if verb == "dev.run":
            entry = params["entry"]
            solver_params, seed = params.get("params", {}), params.get("seed", 0)
            validate_run_options(self.ledger, bundle, entry, solver_params, seed)
            caps = self.limits(card, seat, head, params, key)
            rid = "dev-" + digest(list(key))[7:]
            job = {**dict(zip(COORDS, coords(card))), **inputs, **caps, "key": list(key),
                   "dev_run_id": rid, "card": head["card"], "seat_id": seat["seat_id"],
                   "generation": seat["generation"], "deadline_utc_ms": card["deadline_utc_ms"],
                   "bundle": bundle, "entry": entry, "params": solver_params, "seed": seed}
            response = {"dev_run_id": rid}
            extras = [("dev-admissions", job, rid)]
        else:
            if verb == "freeze":
                payload = {"artifact": json.loads(self.ledger.get(bundle)),
                           "checks": self.freeze_checks(card, bundle)}
            else:
                payload = report_payload(params["content"])
                payload["checks"].update(evaluate(card["acceptance"]["machine_checks"], "report"))
            record = self.tasks.prepare_delivery(card, head, payload)
            record["machine_checks"] = payload["checks"]["summary"]
            response = dict(record, receipt=digest(record))
            extras = [self.tasks.delivery_item(record, key)]
        index = {"key": list(key), "params": params_hash, "receipt": response}
        extras.append(("dev-requests", index, digest(list(key))))
        self.tasks.publish(changes, extras)
        self.requests[key] = index
        if verb == "dev.run":
            self.jobs[rid] = job
            self.schedule(rid)
        else:
            self.tasks.deliveries[coords(card)] = record
        return response

    def freeze_checks(self, card, bundle):
        runs = []
        previous_bundles = set()
        card_digest = self.tasks.head(card["task_id"])["card"]
        for rid, job in self.jobs.items():
            if coords(job) != coords(card) or job["seat_id"] != card["seat_id"] or job["card"] != card_digest:
                continue
            if job["bundle"] != bundle:
                previous_bundles.add(job["bundle"])
                continue
            runs.append(verified_run(self.ledger, self.root, job, self.outcomes[rid]))
        scope = coverage(card["inputs"], runs)
        criteria = card["acceptance"]["machine_checks"]
        warnings = []
        if previous_bundles and not any(r["verdict_digest"] for r in runs):
            warnings.append("changed_bundle_without_matching_witness")
        if scope["missing"] or scope["unknown_catalogs"] or not scope["required"]:
            warnings.append("incomplete_required_verdict_coverage")
        return {"kind": "freeze_receipt", "bundle": bundle, "runs": runs, "criteria": criteria,
                "coverage": scope, "warnings": warnings, "other_bundles": sorted(previous_bundles),
                **evaluate(criteria, "final_freeze", coverage=scope, runs=runs)}
