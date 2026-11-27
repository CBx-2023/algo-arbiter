"""Operator-only, networkless cross-seat identity test; print assertion outcomes only."""
import json
import os
import sys
from pathlib import Path
from lab.daemon.client import call


def request(uid, gid, endpoint, sid, gen, token, task):
    rd, wr = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(rd)
        verdict = b"failed"
        try:
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
            caps = next(v for v in Path("/proc/self/status").read_text().splitlines() if v.startswith("CapEff:"))
            if int(caps.split()[1], 16) != 0:
                raise RuntimeError("expected unprivileged child")
            answer = call("/run/d3/"+endpoint+".sock", token, "task.show", seat_id=sid, generation=gen, task_id=task)
            if answer.get("ok"):
                if answer["result"]["card"]["task_id"] == task and answer["result"]["card"]["seat_id"] == sid:
                    verdict = b"ok"
            elif answer.get("error") in ("unauthorized","denied"):
                verdict = answer["error"].encode()
        except PermissionError:
            verdict = b"os_denied"
        finally:
            os.write(wr,verdict)
            os._exit(0)
    os.close(wr)
    with os.fdopen(rd,"rb") as f:
        result = f.read()
    _, status = os.waitpid(child,0)
    if status:
        raise RuntimeError("peer validation child failed")
    return result.decode()


def main():
    tokens = {name:(Path("/run/operator")/(name+".token")).read_text().strip() for name in ("seat","peer","peer-old")}
    generation, peer_generation = map(int, sys.argv[1:3])
    # Defaults are the M1-10a pilot; the MVP passes its own seat id and (work, peer) tasks.
    seat_id, task, peer_task = (sys.argv[3:6] if len(sys.argv) > 3
                                else ("seat-lite-1", "M1-10a-work", "M1-10a-peer"))
    seats = [(21001,22001,seat_id,generation,tokens["seat"],task),
             (21004,22004,"seat-lite-check",peer_generation,tokens["peer"],peer_task)]
    checks = {}
    for me,other in (seats,seats[::-1]):
        uid,gid,sid,g,token,task = me
        _,_,osid,og,otoken,otask = other
        checks[sid] = {
            "own_task_allowed":request(uid,gid,sid,sid,g,token,task) == "ok",
            "swapped_token_denied":request(uid,gid,sid,sid,g,otoken,task) == "unauthorized",
            "swapped_endpoint_denied_by_os":request(uid,gid,osid,osid,og,otoken,otask) == "os_denied",
            "foreign_task_denied":request(uid,gid,sid,sid,g,token,otask) == "denied",
        }
    uid,gid,sid,g,token,task = seats[1]
    checks[sid]["retired_generation_denied"] = request(uid,gid,sid,sid,g-1,tokens["peer-old"],task) == "unauthorized"
    if not all(all(v.values()) for v in checks.values()):
        raise RuntimeError("cross-seat isolation mismatch: "+json.dumps(checks))
    print(json.dumps(checks,sort_keys=True))


if __name__ == "__main__":
    main()
