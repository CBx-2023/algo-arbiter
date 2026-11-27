"""One D3 seat on an isolated Docker bridge. Only its model gateway has an egress network."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import sys
import subprocess
import tempfile
import time
import uuid

IMAGE = "sapper-lab-solver:v1"
MODEL = "deepseek-flash"
GLOBAL_VOLUME = "sapper-lab-d010-model-budget"
HARDEN = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
          "--pids-limit", "96", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=64m"]
PROXY_FREE = [arg for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
              for arg in ("-e", name + "=")] + ["-e", "NO_PROXY=*", "-e", "no_proxy=*"]


def docker(*args, data=None, timeout=120, check=True):
    return subprocess.run(["docker", *map(str, args)], input=data.encode() if isinstance(data, str) else data,
                          capture_output=True, timeout=timeout, check=check)


def mount(kind, src, dst, ro=True):
    if any("," in str(path) for path in (src, dst)):
        raise ValueError("Docker mount paths containing a comma are unsupported")
    return ["--mount", f"type={kind},src={src},dst={dst}" + (",readonly" if ro else "")]


def bind(src, dst, ro=True):
    return mount("bind", src, dst, ro)


def vol(src, dst, ro=True):
    return mount("volume", src, dst, ro)


def stdout(cp):
    return cp.stdout.decode()


class IsolationError(RuntimeError):
    """A public, stable diagnostic code; messages contain no paths or response content."""


def check_provider_bind(gateway, agent, key_path):
    dest = "/run/private/upstream.key"
    original = str(key_path.resolve())
    aliases = {original}
    # Docker Desktop can report the VM spelling after connecting a second
    # bridge to a created container. Match only this exact known translation.
    if sys.platform == "darwin":
        aliases.add("/host_mnt" + original)
    requested = [m for m in gateway["HostConfig"]["Mounts"] if m.get("Target") == dest or m.get("Source") in aliases]
    actual = [m for m in gateway["Mounts"] if m["Destination"] == dest or m.get("Source") in aliases]
    safe = (len(requested) == len(actual) == 1 and requested[0].get("Type") == "bind"
            and requested[0].get("ReadOnly") is True and requested[0].get("Target") == dest
            and requested[0].get("Source") in aliases and actual[0].get("Type") == "bind"
            and actual[0]["Destination"] == dest and actual[0]["RW"] is False and actual[0]["Source"] in aliases
            and not any(m["Destination"] == dest or m.get("Source") in aliases for m in agent["Mounts"]))
    if not safe:
        raise IsolationError("provider_bind_mismatch")


class SeatContainers:
    sockets = "/run/d3"
    auth = "/run/operator"
    work = "/seat-work"
    seat_id = "seat-lite-1"
    seat_uid = 21001
    seat_gid = 22001
    gateway_port = 8000

    def __init__(self, repo, linux_deps, *, phase="fake", state_volume=None,
                 gateway_state_volume=None, key_file=None, resume_preflight=False, seat_id=None,
                 seed_files=None, dataset=None, fake_scenario="pilot", tasks=("M1-10a-work", "M1-10a-peer"),
                 prefix="sl10a"):
        """Defaults reproduce the M1-10a pilot. The MVP code card passes its own seat id, the
        exact BGA seed files (basenames under solvers/bga), the dev catalog file to mount,
        the fake scenario and its (work, peer) task ids."""
        if phase not in ("fake", "real") or (phase == "fake" and key_file is not None):
            raise ValueError("fake seats use an offline fake upstream without a key-file")
        if resume_preflight and (phase != "real" or not state_volume):
            raise ValueError("resume requires the existing real pilot state and meter")
        self.resume_preflight = resume_preflight
        if seat_id is not None:
            self.seat_id = seat_id
        self.seed_files = None if seed_files is None else sorted(seed_files)
        if self.seed_files is not None and any("/" in f or f.startswith(".") or not f.endswith(".py")
                                               for f in self.seed_files):
            raise ValueError("seed files are basenames of Python modules under solvers/bga")
        self.dataset = Path(dataset) if dataset else None
        if fake_scenario not in ("pilot", "code"):
            raise ValueError("unknown fake upstream scenario")
        self.fake_scenario = fake_scenario
        self.tasks = tuple(tasks)
        self.generation, self.peer_generation = 1, 2
        self.repo = Path(repo).resolve()
        self.deps = Path(linux_deps).resolve()
        self.phase = phase
        self.key_file = Path(key_file) if key_file else None
        self.prefix = prefix + "-" + uuid.uuid4().hex[:10]
        self.operator_uid = os.getuid() or 21000
        self.operator_gid = 21000
        if self.operator_uid in (21001, 21002, 21003, 21004):
            raise ValueError("operator UID collides with a fixture seat")
        self.op_user = f"{self.operator_uid}:{self.operator_gid}"
        self.state_volume = state_volume or self.prefix + "-state"
        self.gateway_state_volume = gateway_state_volume or (GLOBAL_VOLUME if phase == "real" else self.prefix + "-meter")
        if phase == "real" and self.gateway_state_volume != GLOBAL_VOLUME:
            raise ValueError(f"the shared D-010 gateway meter must be {GLOBAL_VOLUME}")
        if self.state_volume == self.gateway_state_volume:
            raise ValueError("use distinct D3 and model state volumes")
        self.ctrl = self.prefix + "-control"
        self.gw = self.prefix + "-gateway"
        self.agent_name = self.prefix + "-agent"
        self.inside = self.prefix + "-internal"
        self.outside = self.prefix + "-egress"
        self._keep_state = bool(state_volume) or phase == "real"
        self._keep_meter = bool(gateway_state_volume) or phase == "real"
        self._stack = ExitStack()

    def _volume(self, name, keep=False, fresh=True):
        if fresh and docker("volume", "inspect", name, check=False).returncode == 0:
            raise FileExistsError(f"new state required: {name}")
        docker("volume", "create", name)
        if not keep:
            self._stack.callback(docker, "volume", "rm", name, check=False)
        return stdout(docker("volume", "inspect", "--format", "{{.Mountpoint}}", name)).strip()

    def _network(self, name, internal):
        args = ["--internal", "-o", "com.docker.network.bridge.gateway_mode_ipv4=isolated"] if internal else []
        docker("network", "create", "--driver", "bridge", "--ipv6=false", *args, name)
        self._stack.callback(docker, "network", "rm", name, check=False)

    def _container(self, name, args, *, extra_net=None, alias=None):
        docker("create", "--name", name, *args)
        self._stack.callback(docker, "rm", "-f", name, check=False)
        if extra_net:
            docker("network", "connect", "--alias", alias, extra_net, name)
        docker("start", name)

    def __enter__(self):
        try:
            self._setup()
        except BaseException:
            self._stack.close()
            raise
        return self

    def __exit__(self, *exc):
        self._stack.close()

    def _setup(self):
        if self.phase == "real":
            if self.key_file is None:
                raise ValueError("operator needs to supply the provider credential")
            info = self.key_file.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != self.operator_uid or info.st_mode & 0o077:
                raise ValueError("expected an operator-owned private regular credential file")
        if self.resume_preflight:
            for name in (self.state_volume, self.gateway_state_volume):
                if docker("volume", "inspect", name, check=False).returncode:
                    raise ValueError("resume requires both original volumes")
        temp = Path(self._stack.enter_context(tempfile.TemporaryDirectory(prefix="d3-seat-config-")))
        pth = temp / "m1-seat.pth"
        pth.write_text("/deps\n")
        pth.chmod(0o644)
        deps = bind(self.deps, "/deps") + bind(pth, "/usr/local/lib/python3.12/site-packages/m1-seat.pth")
        code = bind(self.repo / "lab", "/app/lab") + bind(self.repo / "docs/design/d3", "/app/docs/design/d3")
        self._network(self.inside, True)
        self._network(self.outside, self.phase == "fake")
        self.control_state = self._volume(self.state_volume, self._keep_state, fresh=not self.resume_preflight)
        self._volume(self.gateway_state_volume, self._keep_meter, fresh=self.phase != "real")
        self._workvol = self.prefix + "-work"
        self._authvol = self.prefix + "-auth"
        self._sockvol = self.prefix + "-sockets"
        self._issuevol = self.prefix + "-issuer"
        self._audvol = self.prefix + "-audit"
        self.work_mount = self._volume(self._workvol)
        self.auth_mount = self._volume(self._authvol)
        self.socket_mount = self._volume(self._sockvol)
        self.issue_mount = self._volume(self._issuevol)
        self._volume(self._audvol)
        volumes = (vol(self.state_volume, self.control_state, False) + vol(self._workvol, self.work, False)
                   + vol(self._authvol, self.auth, False) + vol(self._sockvol, self.sockets, False)
                   + vol(self._audvol, "/run/auditor", False))
        # A bounded, networkless ownership setup. It has neither a daemon socket nor the provider key.
        init = """
import json, os, secrets, shutil, sys
from pathlib import Path
uid, gid, state, seeds = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], json.loads(sys.argv[4])
for path, mode in [(state,0o700),('/meter',0o700),('/run/operator',0o700),('/run/d3',0o711),('/issuer',0o700)]:
    if path in (state, '/meter') and any(Path(path).iterdir()):
        info = os.stat(path)
        if (info.st_uid, info.st_gid, info.st_mode & 0o777) != (uid, gid, mode):
            raise ValueError("existing private authority ownership or mode mismatch")
    else:
        os.chown(path, uid, gid); os.chmod(path,mode)
os.chown("/run/auditor",21003,22003);os.chmod("/run/auditor",0o700)
os.umask(0o027)
work = Path('/seat-work')
dst=work/'solvers/bga'
dst.mkdir(parents=True)
for f in (sorted(Path('/seed').glob('*.py')) if seeds is None else [Path('/seed')/n for n in seeds]):
    shutil.copyfile(f,dst/f.name)
for p in [work,*work.rglob('*')]:
    os.chown(p,21001,22001); os.chmod(p,0o2750 if p.is_dir() else 0o640)
p=Path('/run/operator/admin.token')
p.write_text(secrets.token_urlsafe(32)); p.chmod(0o600); os.chown(p,uid,gid)
"""
        docker("run", "--rm", "--network", "none", "--user", "0:0", "--cap-drop", "ALL",
               "--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER", "--read-only",
               *volumes, *vol(self.gateway_state_volume, "/meter", False), *vol(self._issuevol,"/issuer",False),
               *bind(self.repo/"solvers/bga", "/seed"), IMAGE, "python", "-B", "-c", init,
               self.operator_uid, self.operator_gid, self.control_state, json.dumps(self.seed_files))
        docker_socket = "/var/run/docker.sock"
        socket_gid = stdout(docker("run", "--rm", "--network", "none", "--user", "0:0",
                                   "--cap-drop", "ALL", *bind(docker_socket, docker_socket), IMAGE,
                                   "stat", "-c", "%g", docker_socket)).strip()
        groups = [arg for g in sorted({socket_gid, "22001", "22002", "22003", "22004"}) for arg in ("--group-add", g)]
        self._container(self.ctrl, [
            "--network", "none", "--user", self.op_user, *groups, *HARDEN, *PROXY_FREE,
            *volumes, *vol(self.gateway_state_volume, "/meter", ro=True), *bind(docker_socket, docker_socket), *code, *deps, *bind(self.repo/"spec", "/app/spec"),
            *bind(self.repo/"solvers/bga", "/app/solvers/bga"),
            *bind(self.repo/"packages/scheduling", "/app/packages/scheduling"), *bind(self.repo/"ops/seat", "/app/ops/seat"),
            "-e", "PYTHONPATH=/app:/deps", "-e", "LAB_D3_STATE="+self.control_state, "-w", "/app",
            IMAGE, "python", "-B", "-m", "lab.daemon.server", "--state", self.control_state,
            "--sockets", self.sockets, "--admin-token-file", self.auth+"/admin.token", "--gateway-state", "/meter"])
        self._wait(self.ctrl, "import socket;s=socket.socket(socket.AF_UNIX);s.connect('/run/d3/admin.sock');s.close()")
        if self.phase == "fake":
            self._container(self.prefix + "-upstream", [
                "--network", self.outside, "--network-alias", "fake-upstream", "--user", self.op_user,
                *HARDEN, *PROXY_FREE, *bind(self.repo/"ops/seat", "/app/ops/seat"), "-e", "PYTHONPATH=/app", "-w", "/app", IMAGE,
                "python", "-B", "-m", "ops.seat.fake_model", "--port", "8001", "--scenario", self.fake_scenario])
            self._wait(self.prefix + "-upstream", "import socket;socket.create_connection(('127.0.0.1',8001),timeout=1).close()")
            gw_mode = ["serve-fake", "--upstream", "http://fake-upstream:8001/v1/chat/completions"]
            secret = []
        else:
            if self.key_file is None:
                raise ValueError("real gateway requires an operator-supplied key file")
            if self.key_file.is_symlink() or not self.key_file.is_file():
                raise ValueError("expected a regular key file")
            gw_mode = ["serve", "--key-file", "/run/private/upstream.key"]
            secret = bind(self.key_file.resolve(), "/run/private/upstream.key")
        # Bind the ledger read-only; only the trusted gateway owns the spend database.
        self._container(self.gw, [
            "--network", self.outside, "--user", self.op_user, *HARDEN, *PROXY_FREE, *code, *deps,
            *bind(self.control_state+"/l0", self.control_state+"/l0"), *vol(self.gateway_state_volume, "/meter", False),
            *vol(self._issuevol, self.auth, False), *secret, "-e", "PYTHONPATH=/app:/deps", "-w", "/app",
            IMAGE, "python", "-B", "-c", "import os,socket,sys;os.execv(sys.executable,[sys.executable,'-B','-m','lab.gateway',*sys.argv[1:],'--bind',socket.gethostbyname('gateway')])", *gw_mode, "--state", "/meter",
            "--daemon-l0", self.control_state+"/l0", "--port", str(self.gateway_port)],
            extra_net=self.inside, alias="gateway")
        self._wait(self.gw, f"import urllib.request;urllib.request.urlopen('http://gateway:{self.gateway_port}/health',timeout=1).read()")

    @staticmethod
    def _wait(name, code):
        for _ in range(50):
            if docker("exec", name, "python", "-B", "-c", code, check=False).returncode == 0:
                return
            if stdout(docker("inspect","--format","{{.State.Running}}",name)).strip() != "true":
                break
            time.sleep(.1)
        raise RuntimeError(f"managed service did not become ready: {name}")

    def operator(self, argv, data=None, uid=None):
        identity = f"{uid[0]}:{uid[1]}" if uid else self.op_user
        return stdout(docker("exec", "-i", "--user", identity, self.ctrl, *argv, data=data))

    def gateway(self, argv, data=None):
        return stdout(docker("exec", "-i", "--user", self.op_user, self.gw, *argv, data=data))

    def deliver_auditor_token(self):
        # A single credential is transferred inside the VM to the auditor's private directory.
        code = """
import os, shutil
from pathlib import Path
src=Path('/source/auditor.token'); dst=Path('/dest/auditor.token')
with src.open('rb') as rd, dst.open('xb') as wr:
    shutil.copyfileobj(rd, wr)
dst.chmod(0o400);os.chown(dst,21003,22003);src.unlink()
"""
        docker("run","--rm","--network","none","--user","0:0","--cap-drop","ALL","--cap-add","CHOWN",
               "--cap-add","DAC_OVERRIDE","--cap-add","FOWNER","--read-only",
               *vol(self._authvol,"/source",False),*vol(self._audvol,"/dest",False),IMAGE,"python","-B","-c",code)

    def check_peers(self):
        # Only the trusted fixture can open both private credential files.
        # The actual seat container never mounts the other seat's credential.
        program = (self.repo / "ops/seat/check_container_peers.py").read_bytes()
        cp = docker("run", "--rm", "-i", "--network", "none", "--user", "0:0", *HARDEN,
                    "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "DAC_OVERRIDE",
                    *vol(self._authvol,self.auth), *vol(self._sockvol,self.sockets),
                    *bind(self.repo/"lab/daemon/client.py","/app/lab/daemon/client.py"),
                    "-e","PYTHONPATH=/app",IMAGE,"python","-B","-",self.generation,self.peer_generation,
                    self.seat_id,*self.tasks,data=program)
        return json.loads(stdout(cp))

    def _agent_setup(self):
        # Delivery changes file ownership only. The helper cannot read anything
        # from the gateway's key mount, global meter, daemon state or Docker API.
        chown_tokens = """
import os, stat
from pathlib import Path
for p in (Path('/tokens/seat.token'), Path('/issuer/gateway.token')):
    info=p.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077:
        raise ValueError('expected private token file')
    os.chown(p,21001,22001); p.chmod(0o400)
"""
        docker("run", "--rm", "--network", "none", "--user", "0:0", "--cap-drop", "ALL",
               "--cap-add", "DAC_OVERRIDE", "--cap-add", "CHOWN", "--cap-add", "FOWNER", "--read-only",
               *vol(self._authvol, "/tokens", False), *vol(self._issuevol, "/issuer", False), IMAGE, "python", "-B", "-c", chown_tokens)
        release = self.dataset or self.repo/"packages/scheduling/releases/tiny-v1.1/catalog.json"
        label = "sha256:" + hashlib.sha256(release.read_bytes()).hexdigest()
        lite_files = [arg for source in ("__init__.py", "__main__.py", "agent.py", "tools.py")
                      for arg in bind(self.repo/"lab/agents/lite"/source, "/app/lab/agents/lite/"+source)]
        # The agent sees precisely one socket inode, two personal credentials,
        # its work volume, published code and the data assigned to the seat.
        self._container(self.agent_name, [
            "--network", self.inside, "--dns", "127.0.0.1", "--dns-option", "attempts:1",
            "--dns-option", "timeout:1", "--user", f"{self.seat_uid}:{self.seat_gid}", *HARDEN, *PROXY_FREE,
            "--memory", "256m", "--cpus", "1", *vol(self._workvol, "/work", False),
            *lite_files,
            *bind(self.repo/"lab/daemon/client.py", "/app/lab/daemon/client.py"),
            *bind(release, "/inputs/dataset/"+label),
            *bind(self.repo/"packages/scheduling/releases.lock.json", "/package/releases.lock.json"),
            *bind(self.socket_mount+"/"+self.seat_id+".sock", "/run/seat.sock"),
            *bind(self.auth_mount+"/seat.token", "/run/seat.token"),
            *bind(self.issue_mount+"/gateway.token", "/run/gateway.token"),
            "-e", "PYTHONPATH=/app", "-e", "LAB_SEAT_SOCKET=/run/seat.sock", "-e", "LAB_SEAT_ID="+self.seat_id,
            "-e", "LAB_SEAT_GENERATION="+str(self.generation), "-e", "LAB_SEAT_TOKEN_FILE=/run/seat.token",
            "-e", "LAB_GATEWAY_URL=http://gateway:8000/v1", "-e", "LAB_GATEWAY_TOKEN_FILE=/run/gateway.token",
            "-w", "/work", IMAGE, "python", "-B", "-c", "import time;time.sleep(3600)"])

    def isolation(self, task_id, foreign_task_id=None):
        cfg = json.loads(stdout(docker("inspect", self.agent_name)))[0]
        if set(cfg["NetworkSettings"]["Networks"]) != {self.inside}:
            raise IsolationError("agent_network_membership")
        net = json.loads(stdout(docker("network", "inspect", self.inside)))[0]
        if (not net["Internal"] or {item["Name"] for item in net["Containers"].values()} != {self.gw,self.agent_name}
                or net["Options"].get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated"):
            raise IsolationError("internal_bridge_configuration")
        gw = json.loads(stdout(docker("inspect",self.gw)))[0]
        if set(gw["NetworkSettings"]["Networks"]) != {self.inside,self.outside}:
            raise IsolationError("gateway_network_membership")
        mounts = sorted((m["Destination"], bool(m["RW"])) for m in cfg["Mounts"])
        expected = {"/work", "/package/releases.lock.json", "/app/lab/daemon/client.py", "/run/seat.sock",
                    "/run/seat.token", "/run/gateway.token"}
        expected.update("/app/lab/agents/lite/"+f for f in ("__init__.py","__main__.py","agent.py","tools.py"))
        if set(dest for dest,_ in mounts if not dest.startswith("/inputs/dataset/")) != expected or any(
                rw for dest,rw in mounts if dest != "/work") or not cfg["HostConfig"]["ReadonlyRootfs"]:
            raise IsolationError("agent_mount_configuration")
        if self.phase == "real":
            check_provider_bind(gw, cfg, self.key_file)
            # Resolve on the operator host. The seat checks the actual address even when its own DNS is restricted.
            addresses = sorted({r[4][0] for r in socket.getaddrinfo("api.deepseek.com", 443, family=socket.AF_INET)})
        else:
            addresses = [json.loads(stdout(docker("inspect", self.prefix + "-upstream")))[0]["NetworkSettings"]["Networks"][self.outside]["IPAddress"]]
        probe = (self.repo/"ops/seat/inspect_lite_container.py").read_bytes()
        facts = json.loads(stdout(docker("exec","-i",self.agent_name,"python","-B","-",self.phase,self.control_state,task_id,
                                      foreign_task_id or "Unassigned-pilot-task",*addresses,data=probe)))
        return {**facts, "internal_network": True, "internal_members": ["agent","gateway"], "mounts": mounts}

    def audit_logs(self):
        """Scan stdout/stderr of the actual processes inside the key-holding gateway."""
        scope = ["gateway", "daemon", "agent"]
        results = {}
        key_args = ["--fake-key"] if self.phase == "fake" else ["--key-file", "/run/private/upstream.key"]
        for role, name in zip(scope, [self.gw, self.ctrl, self.agent_name]):
            with subprocess.Popen(["docker", "logs", name], stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT) as source:
                audit = subprocess.run(["docker", "exec", "-i", "--user", self.op_user, self.gw,
                                        "python", "-B", "-m", "lab.gateway", "audit", "--state", "/meter",
                                        *key_args, "--stdin-log"], stdin=source.stdout, capture_output=True, timeout=90)
                source.stdout.close()
                if source.wait(timeout=30) != 0 or audit.returncode != 0:
                    raise RuntimeError(f"gateway secret scan failed for {role}")
                results[role] = json.loads(audit.stdout)
        audited = self.gateway(["python", "-B", "-m", "lab.gateway", "audit", "--state", "/meter",
                                *key_args, "--stdin-log"], self._exec_log)
        results["agent_exec"] = json.loads(audited)
        return results

    def agent(self, task_id, model=MODEL, max_turns=24, foreign_task_id=None, on_preflight=None,
              extra_args=(), timeout=1800):
        def report(stage, status, **extra):
            if on_preflight:
                on_preflight({"stage": stage, "status": status, **extra})
        stage = "agent_setup"
        try:
            report(stage, "started")
            self._agent_setup()
            stage = "agent_isolation"
            report(stage, "started")
            proof = self.isolation(task_id, foreign_task_id)
            report(stage, "passed", proof=proof)
        except Exception as exc:
            code = str(exc) if isinstance(exc, IsolationError) else type(exc).__name__
            report(stage, "failed", code=code)
            raise
        cp = docker("exec", self.agent_name, "python", "-B", "-m", "lab.agents.lite",
                    "--task-id", task_id, "--model", model, "--max-turns", max_turns, *extra_args,
                    timeout=timeout, check=False)
        self._exec_log = cp.stdout + cp.stderr
        return {"exit_code": cp.returncode, "output": stdout(cp), "isolation": proof}
