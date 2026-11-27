"""Run in the pi agent container (python3 -B -): pi's own runtime reaches the gateway and nothing else.

Arguments: the outside addresses that must be unreachable (the fake upstream or the provider's IPs).
Prints one JSON object of facts; exits non-zero if any boundary fact is false.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

NODE = r"""
const dns = require('node:dns').promises;
const targets = JSON.parse(process.argv[1]);
(async () => {
  const out = {};
  try { await fetch('http://gateway:8000/health', {signal: AbortSignal.timeout(5000)}).then(r => { out.gateway = r.status; }); }
  catch (e) { out.gateway = 'error'; }
  out.blocked = {};
  for (const url of targets) {
    try { await fetch(url, {signal: AbortSignal.timeout(4000)}); out.blocked[url] = false; }
    catch (e) { out.blocked[url] = true; }
  }
  out.dns_blocked = {};
  for (const host of ['pi.dev', 'registry.npmjs.org', 'api.deepseek.com', 'github.com']) {
    try { await dns.lookup(host); out.dns_blocked[host] = false; } catch (e) { out.dns_blocked[host] = true; }
  }
  console.log(JSON.stringify(out));
})();
"""


def main():
    outside = sys.argv[1:]
    urls = ["https://pi.dev/", "https://registry.npmjs.org/", "https://api.deepseek.com/", "https://github.com/",
            "http://1.1.1.1/", "https://1.1.1.1/"] + [u for ip in outside for u in (f"http://{ip}:8001/", f"https://{ip}/")]
    cp = subprocess.run(["node", "-e", NODE, json.dumps(urls)], capture_output=True, text=True, timeout=120,
                        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/home/seat")})
    net = json.loads(cp.stdout)
    version = subprocess.run(["pi", "--version"], capture_output=True, text=True, timeout=60,
                             env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "PI_OFFLINE": "1",
                                  "PI_TELEMETRY": "0", "PI_SKIP_VERSION_CHECK": "1"}).stdout.strip()
    home = Path(os.environ.get("HOME", "/home/seat"))
    info = home.stat()
    mounts = Path("/proc/self/mounts").read_text().split("\n")
    facts = {
        "pi_version": version,
        "node_gateway_reachable": net.get("gateway") == 200,
        "node_external_blocked": all(net["blocked"].values()),
        "node_dns_blocked": all(net["dns_blocked"].values()),
        "private_home_tmpfs": any(line.split()[1:3] == [str(home), "tmpfs"] for line in mounts if line)
                              and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
        "home_outside_workspace": not str(home.resolve()).startswith("/work"),
        "no_pi_config_in_workspace": not Path("/work/.pi").exists(),
        "rg_and_fd_present": all(subprocess.run([b, "--version"], capture_output=True).returncode == 0
                                 for b in ("rg", "fdfind")),
    }
    facts["detail"] = net
    print(json.dumps(facts, sort_keys=True))
    if facts["pi_version"] != "1.5.2" or not all(v for k, v in facts.items() if k not in ("detail", "pi_version")):
        sys.exit("pi seat boundary failed: " + ",".join(k for k, v in facts.items() if v is False))


if __name__ == "__main__":
    main()
