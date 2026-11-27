"""R21 §4 seat-side visibility through the real daemon socket (docs/discussion/r21-holdout-review.md).

GREEN: even when a (mistaken) operator card binds the holdout batch digest and a holdout
       instance digest as inputs, the seat's catalogs never project holdout members, dev.run
       refuses them without an admission record, and the refusal text carries no digest beyond
       what the card itself already contained. The daemon's input resolution is a closed
       allowlist of two public catalogs, so membership is not observable through it.
Observation (documented, not a failure): input.list echoes card["inputs"] verbatim and
       input.path returns "/inputs/<kind>/<digest>" for any bound digest; the daemon has no
       holdout denylist, so isolation rests on the operator never binding a holdout digest.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture import CLAIM, ROOT, STUDY, now_ms, small_plan  # noqa: E402

from lab.daemon.tests.test_socket import SocketFixture  # noqa: E402
from lab.holdout.service import Holdout  # noqa: E402
from lab.runner import Runner  # noqa: E402


class SeatCannotReachHoldout(SocketFixture):
    def setUp(self):
        super().setUp()
        self.hbase = Path(tempfile.mkdtemp(prefix="r21-seat-")).resolve()
        self.addCleanup(shutil.rmtree, self.hbase, ignore_errors=True)
        h = Holdout(self.hbase / "l0")
        reg = h.preregister(STUDY, CLAIM, small_plan())
        h.approve(STUDY, "derive", reg["preregistration"], "A-seat", now_ms() + 600_000)
        self.batch = h.derive(STUDY)["batch"]
        runner = Runner(h.runner_path(STUDY))
        self.members = [r["instance"] for r in runner.ledger.records("registered")]
        self.rules = runner.ledger.records("registered")[0]["rules"]

    def test_bound_holdout_digests_are_still_unreachable(self):
        self.bootstrap()
        package = ROOT / "packages/scheduling"
        tiny = json.loads((package / "releases.lock.json").read_bytes())["releases"]["tiny-v1.1"]["catalog"]
        inputs = [{"kind": "dataset", "digest": tiny["sha256"]},
                  {"kind": "dataset", "digest": self.batch},
                  {"kind": "artifact", "digest": self.members[0]},
                  {"kind": "rules", "digest": self.rules}]
        card = self.work(inputs=inputs)
        self.issue(card)
        self.advance(card)
        listed = self.success(self.do(card, "input.list"))
        projected = json.dumps(listed["catalogs"])
        self.assertEqual([c["catalog"] for c in listed["catalogs"]], [tiny["sha256"]])
        self.assertFalse(any(x in projected for x in [self.batch, *self.members]))
        # Observation: the card's own bindings are echoed back unchanged.
        self.assertEqual(listed["inputs"], inputs)
        path = self.success(self.do(card, "input.path", kind="dataset", digest=self.batch))
        self.assertEqual(path["path"], f"/inputs/dataset/{self.batch}")
        # dev.run cannot be pointed at any holdout coordinate.
        for n, (catalog, instance) in enumerate([(self.batch, self.members[0]),
                                                 (tiny["sha256"], self.members[0]),
                                                 (self.batch, self.members[1])]):
            reply = self.do(card, "dev.run", catalog=catalog, instance=instance,
                            entry=["python3", "solver.py"], request_key=f"probe-{n}")
            self.assertEqual(reply.get("error"), "denied", reply)
            text = json.dumps(reply)
            self.assertFalse(any(m in text for m in self.members[1:]), "unbound holdout member echoed")
        self.assertEqual(len(self.records("dev-admissions")), 0)
        log = (self.base / "daemon.log").read_text(errors="replace")
        self.assertFalse(any(m in log for m in self.members), "holdout instance digest in daemon log")
