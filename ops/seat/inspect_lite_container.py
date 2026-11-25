"""Run in the actual agent container; only explicit positive and negative control addresses."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import hashlib
from lab.daemon.client import call
from urllib.request import ProxyHandler, build_opener


def denied_connection(host, port):
    try:
        with socket.create_connection((host, port), timeout=2):
            return False
    except OSError:
        return True


def main():
    phase, control_state, task_id, foreign_task, *external_ips = sys.argv[1:]
    if os.getuid() == 0:
        raise RuntimeError("seat must use a non-root UID")
    with build_opener(ProxyHandler({})).open("http://gateway:8000/health", timeout=5) as resp:
        if resp.status != 200:
            raise RuntimeError("gateway health check failed")
    facts = {"gateway_health": True, "uid": os.getuid()}
    facts["external_ip_blocked"] = denied_connection("1.1.1.1",443)
    facts["outside_peer_blocked"] = bool(external_ips) and all(
        denied_connection(ip,443 if phase == "real" else 8001) for ip in external_ips)
    if phase == "real":
        facts["provider_hostname_blocked"] = denied_connection("api.deepseek.com",443)
    facts["no_default_route"] = all(row.split()[1] != "00000000"
                                    for row in Path("/proc/net/route").read_text().splitlines()[1:])
    facts["forbidden_paths_absent"] = all(not Path(p).exists() for p in (
        "/run/private/upstream.key", "/var/run/docker.sock", "/run/d3/admin.sock", "/run/d3/seat-aud-1.sock",
        "/run/operator", "/meter", "/app/packages", "/app/spec", "/app/.git", "/heldout", "/l0", control_state, "/seat-work"))
    facts["no_tmux_or_provider_credentials"] = (
        not os.environ.get("TMUX") and not any("DEEPSEEK" in k or k in {"OPENAI_API_KEY","DOCKER_HOST"} for k in os.environ)
        and not list(Path("/tmp").glob("tmux-*/default")))
    files = list(Path("/inputs/dataset").iterdir())
    facts["assigned_catalog_readable"] = len(files) == 1 and bool(json.loads(files[0].read_bytes())["entries"])
    for path in [Path("/inputs"),Path("/package")]:
        try:
            with tempfile.NamedTemporaryFile(dir=path):
                pass
        except PermissionError:
            continue
        except OSError as exc:
            if exc.errno == 30:
                continue
            raise
        raise RuntimeError("read-only mount unexpectedly writable")
    facts["readonly_inputs_and_application"] = True
    with tempfile.NamedTemporaryFile(dir="/work") as f:
        f.write(b"seat-io");f.flush()
        facts["workspace_rw"] = Path(f.name).read_bytes() == b"seat-io"
    endpoint = os.environ["LAB_SEAT_SOCKET"]
    token = Path(os.environ["LAB_SEAT_TOKEN_FILE"]).read_text().strip()
    seat = os.environ["LAB_SEAT_ID"]
    gen = int(os.environ["LAB_SEAT_GENERATION"])
    def auth(verb, *, secret=token, generation=gen, **params):
        return call(endpoint, secret, verb, seat_id=seat, generation=generation, **params)
    listing = auth("task.list")
    view = auth("task.show",task_id=task_id)
    facts["own_card_visible"] = (listing["ok"] and view["ok"] and
        any(row["task_id"] == task_id for row in listing["result"]["tasks"]) and
        view["result"]["card"]["seat_id"] == seat)
    if not facts["own_card_visible"]:
        raise RuntimeError("authorized task projection unavailable")
    card = view["result"]["card"]
    coords = {k:card[k] for k in ("task_id","revision","attempt")}
    dataset = next(item for item in card["inputs"] if item["kind"] == "dataset")
    catalog = auth("input.path",**coords,**dataset)
    facts["input_path_readable"] = (catalog["ok"] and
        "sha256:"+hashlib.sha256(Path(catalog["result"]["path"]).read_bytes()).hexdigest() == dataset["digest"])
    facts["wrong_token_denied"] = auth("task.list",secret="invalid-probe-token").get("error") == "unauthorized"
    facts["wrong_generation_denied"] = auth("task.list",generation=gen+1).get("error") == "unauthorized"
    facts["other_task_denied"] = auth("task.show",task_id=foreign_task).get("error") == "denied"
    facts["accept_verb_denied"] = auth("task.accept",**coords).get("error") == "denied"
    after = auth("task.show",task_id=task_id)
    facts["probe_did_not_claim_task"] = (view["result"]["state"] == "issued" and
                                           after["ok"] and after["result"]["events"] == view["result"]["events"])
    if not all(v for v in facts.values()):
        raise RuntimeError("seat boundary failed: " + ",".join(k for k,v in facts.items() if not v))
    print(json.dumps(facts, sort_keys=True))


if __name__ == "__main__":
    main()
