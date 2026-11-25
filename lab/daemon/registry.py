"""Seat generations, delegated approvals and expiring opaque credentials."""
import grp
import hashlib
import hmac
import os
from pathlib import Path
import pwd
import secrets
import sys
import time

from .policy import ServiceError, digest, seat_errors, validate


TOKEN_TTL_MS = 15 * 60_000
RENEW_WINDOW_MS = 5 * 60_000


def now_ms():
    return time.time_ns() // 1_000_000


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Registry:
    def __init__(self, ledger, sockets, test_same_uid=False):
        self.ledger = ledger
        self.sockets = Path(sockets)
        self.test_same_uid = test_same_uid
        self.seats = {s["seat_id"]: s for s in ledger.records("seats")}
        issued = ledger.records("seat-credentials")
        self.credentials = {r["seat_id"]: r for r in issued}
        self.identifiers = {r["token_digest"]: r["credential_id"] for r in issued}
        self.revoked = {r["credential_id"] for r in ledger.records("seat-revocations")}
        approvals = {r["id"]: r for r in ledger.records("approvals")}
        for key, seat in self.seats.items():
            validate("seat", seat)
            if seat_errors(seat) or key == "lab-daemon":
                raise ValueError("invalid registered seat")
            approval = approvals[seat["approval"]]
            credential = self.credentials[key]
            self.owner(seat, credential["owner_uid"])
            if ("socket_gid" in approval) != ("socket_gid" in credential):
                raise ValueError("inconsistent seat socket group approval")
            if "socket_gid" in credential:
                gid = credential["socket_gid"]
                if approval["socket_gid"] != gid or self.socket_group(seat, credential["owner_uid"], gid) != gid:
                    raise ValueError("seat socket group does not match the approved group")
            if (approval["object"] != digest(seat) or approval["owner_uid"] != credential["owner_uid"]
                    or credential["generation"] != seat["generation"]
                    or credential["expires_utc_ms"] > approval["expires_utc_ms"]
                    or (self.endpoint_enabled(credential)
                        and seat["endpoint"] != str(self.sockets / (key + ".sock")))):
                raise ValueError("seat registration is inconsistent with its approval or credential")
        self.approvals = approvals

    def endpoint_enabled(self, credential):
        # A dormant legacy record retains its originally approved path. It may be
        # outside the new socket directory; only the next approved generation binds.
        return ("socket_gid" in credential or
                (self.test_same_uid and credential["owner_uid"] == os.geteuid()))

    def owner(self, seat, requested):
        if requested is not None and (type(requested) is not int or not 0 <= requested < 2**32 - 1):
            raise ServiceError("invalid_request", "owner_uid must name a local UID")
        if seat["side"] == "host_restricted":
            try:
                uid = pwd.getpwnam(seat["os_user"]).pw_uid
            except KeyError:
                raise ServiceError("invalid_owner", "the registered OS account must exist") from None
            if requested is not None and requested != uid:
                raise ServiceError("invalid_owner", "owner_uid must match os_user")
        elif requested is not None:
            uid = requested
        elif self.test_same_uid:
            uid = os.geteuid()
        else:
            raise ServiceError("invalid_owner", "owner_uid is required")
        if not self.test_same_uid:
            if uid == os.geteuid() or any(r["owner_uid"] == uid for key, r in self.credentials.items()
                                           if key != seat["seat_id"]):
                raise ServiceError("invalid_owner", "each seat needs a dedicated operating system identity")
        return uid

    def socket_group(self, seat, uid, requested):
        # Same-UID fixtures keep an owner-only endpoint: publishing their
        # normal login group would also admit unrelated local processes.
        if self.test_same_uid and uid == os.geteuid():
            if requested is not None:
                raise ServiceError("invalid_group", "same-UID fixtures use owner-only endpoints")
            return None
        try:
            account = pwd.getpwuid(uid)
        except KeyError:
            account = None  # container UIDs can be deliberately unmapped on the host
        if requested is None and account is None:
            raise ServiceError("invalid_group", "an unmapped seat UID requires an explicit socket_gid")
        gid = account.pw_gid if requested is None else requested
        if type(gid) is not int or not 0 < gid < 2**32 - 1 or gid == os.getegid():
            raise ServiceError("invalid_group", "expected a dedicated seat group")
        if gid not in os.getgroups():
            raise ServiceError("invalid_group", "daemon process needs active membership in the seat group")
        seat_groups = set(os.getgrouplist(account.pw_name, account.pw_gid)) if account else set()
        if account:
            if sys.platform == "darwin" and seat["side"] == "host_restricted" and grp.getgrnam("staff").gr_gid in seat_groups:
                raise ServiceError("invalid_group", "host_restricted user belongs to staff")
            if seat["side"] == "host_restricted" and gid != account.pw_gid:
                raise ServiceError("invalid_group", "host_restricted requires the OS user's primary group")
            if gid not in seat_groups:
                raise ServiceError("invalid_group", "registered user is not a member of the seat group")
        try:
            group = grp.getgrgid(gid)
        except KeyError:
            group = None
        allowed = {os.geteuid(), uid}
        if group:
            if group.gr_name.lower() in {"root", "wheel", "admin", "staff", "users", "everyone", "docker", "sudo"}:
                raise ServiceError("invalid_group", "shared system groups cannot be assigned to seats")
            for name in group.gr_mem:
                try:
                    member_uid = pwd.getpwnam(name).pw_uid
                except KeyError:
                    member_uid = None
                if member_uid not in allowed:
                    raise ServiceError("invalid_group", "seat group has another member")
        if any(a.pw_uid not in allowed and a.pw_gid == gid for a in pwd.getpwall()):
            raise ServiceError("invalid_group", "another user has this primary group")
        for other, cred in self.credentials.items():
            if other == seat["seat_id"]:
                continue
            other_gid = cred.get("socket_gid")
            if other_gid == gid or other_gid in seat_groups:
                raise ServiceError("invalid_group", "registered seats need independent groups")
            try:
                other_account = pwd.getpwuid(cred["owner_uid"])
            except KeyError:
                continue
            if gid in os.getgrouplist(other_account.pw_name, other_account.pw_gid):
                raise ServiceError("invalid_group", "another registered seat belongs to this group")
        return gid

    def prepare(self, seat, expires_utc_ms, owner_uid=None, socket_gid=None, renew_on_activity=False):
        if type(renew_on_activity) is not bool:
            raise ServiceError("invalid_request", "renew_on_activity must be a boolean")
        validate("seat", seat)
        errors = seat_errors(seat)
        if errors:
            raise ServiceError("invalid_seat", "; ".join(errors))
        sid, gen = seat["seat_id"], seat["generation"]
        if sid in {"admin", "lab-daemon"} or seat["endpoint"] != str(self.sockets / (sid + ".sock")):
            raise ServiceError("invalid_endpoint", "expected the dedicated socket for this seat")
        if gen != self.seats.get(sid, {}).get("generation", 0) + 1:
            raise ServiceError("invalid_generation", "generation must advance by exactly one")
        if seat["approval"] in self.approvals:
            raise ServiceError("approval_reused", "approval ID already used")
        issued = now_ms()
        if type(expires_utc_ms) is not int or expires_utc_ms <= issued:
            raise ServiceError("approval_expired", "approval needs a future expiry")
        uid = self.owner(seat, owner_uid)
        gid = self.socket_group(seat, uid, socket_gid)
        approval = dict(id=seat["approval"], subject="Claude，依 D-006", decision="D-006",
                        object=digest(seat), scope={"action": "seat.register", "seat_id": sid,
                                                    "generation": gen, "allowed_verbs": seat["allowed_verbs"]},
                        owner_uid=uid, socket_gid=gid, issued_utc_ms=issued, expires_utc_ms=expires_utc_ms)
        if renew_on_activity:
            approval["scope"]["renew_on_activity"] = True
        token = secrets.token_urlsafe(32)
        credential = dict(credential_id=digest(secrets.token_hex(32)), token_digest=token_hash(token),
                          seat_id=sid, generation=gen, owner_uid=uid, socket_gid=gid,
                          expires_utc_ms=min(expires_utc_ms, issued + TOKEN_TTL_MS))
        return approval, credential, token

    def register(self, seat, approval, credential):
        sid = seat["seat_id"]
        key = f"{sid}/{seat['generation']}"
        result = self.ledger.append_batch([("seats", seat, key), ("approvals", approval, approval["id"]),
                                           ("seat-credentials", credential, key)])
        if result != ["new"] * 3:
            raise ServiceError("conflict", "registration already exists")
        self.seats[sid] = seat
        self.credentials[sid] = credential
        self.identifiers[credential["token_digest"]] = credential["credential_id"]
        self.approvals[approval["id"]] = approval

    def renew(self, seat_id, generation, credential_id, *, activity=False):
        """Renew the current live lease without replacing its secret, generation or approval."""
        if type(seat_id) is not str or type(generation) is not int or type(credential_id) is not str:
            raise ServiceError("invalid_request", "expected seat_id, integer generation and credential_id")
        row = self.credentials.get(seat_id)
        at = now_ms()
        if (row is None or generation != row["generation"] or credential_id != row["credential_id"]
                or credential_id in self.revoked or row["expires_utc_ms"] <= at):
            if activity:
                return None   # A call admitted before expiry may already have committed.
            raise ServiceError("unauthorized", "credential is no longer active")
        approval = self.approvals[self.seats[seat_id]["approval"]]
        until = min(at + TOKEN_TTL_MS, approval["expires_utc_ms"])
        due = row["expires_utc_ms"] - at <= RENEW_WINDOW_MS
        if due and until > row["expires_utc_ms"] and (not activity or approval["scope"].get("renew_on_activity")):
            renewed = dict(row, expires_utc_ms=until)
            key = f"renew/{credential_id}/{row['expires_utc_ms']}"
            if self.ledger.append("seat-credentials", renewed, key) != "new":
                raise ServiceError("conflict", "credential lease already advanced")
            self.credentials[seat_id] = row = renewed
        return {k: row[k] for k in ("seat_id", "generation", "credential_id", "expires_utc_ms")}

    def renew_current(self, credential_id):
        for row in self.credentials.values():
            if row["credential_id"] == credential_id:
                return self.renew(row["seat_id"], row["generation"], credential_id)
        raise ServiceError("unknown_credential", "current credential not found")

    def revoke(self, credential_id):
        if not any(r["credential_id"] == credential_id for r in self.credentials.values()):
            raise ServiceError("unknown_credential", "current credential not found")
        if credential_id not in self.revoked:
            record = dict(credential_id=credential_id, revoked_utc_ms=now_ms())
            if self.ledger.append("seat-revocations", record, credential_id) != "new":
                raise ServiceError("conflict", "revocation conflict")
            self.revoked.add(credential_id)
        return {"credential_id": credential_id}

    def identify(self, token):
        if type(token) is str:
            return self.identifiers.get(token_hash(token))
        return None

    def authenticate(self, endpoint_seat, request, peer_uid):
        row = self.credentials.get(endpoint_seat)
        token = request.get("token")
        if (row is None or type(token) is not str
                or not hmac.compare_digest(token_hash(token), row["token_digest"])
                or row["credential_id"] in self.revoked or row["expires_utc_ms"] <= now_ms()
                or row["owner_uid"] != peer_uid or request.get("seat_id") != endpoint_seat
                or type(request.get("generation")) is not int or request["generation"] != row["generation"]):
            raise ServiceError("unauthorized", "invalid or expired seat credential")
        return self.seats[endpoint_seat], row["credential_id"]
