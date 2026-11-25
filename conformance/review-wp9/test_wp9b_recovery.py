"""WP9b acceptance using the synthetic, sealed chain and a disposable ledger."""
import unittest

import test_contract as fixtures
from lab.notes import ProjectionError, load_sapper, note_key, publish_notes
from lab.referee import BindingError, Referee, RefereeError


class AuthorityAndRecovery(unittest.TestCase):
    def setUp(self):
        self.chain = fixtures.Chain()
        self.chain.setUp()
        self.addCleanup(self.chain.doCleanups)
        self.svc = self.chain.svc
        self.chain.register()
        for obj in (self.chain.inst, self.chain.rules):
            self.svc.ledger.put(fixtures.canon(obj))
        self.run = self.chain.manifest["run_id"]
        self.attempt = self.chain.manifest["attempt"]
        self.accepted = [r for r in self.chain.receipts if r["status"] == "accepted"]

    def publish_chain(self, service):
        for r in self.accepted:
            v = service.judge_capture(self.run, self.attempt, r["capture_id"])
            statuses = service.publish_verdict(v)
            self.assertIn(statuses, (["new", "new"], ["existing", "existing"]))

    def test_by_identity_selects_the_original_winner_after_reopen(self):
        self.publish_chain(self.svc)
        reopened = Referee(self.chain.l0)
        first, status = reopened.select_attempt(self.run, self.attempt)
        self.assertEqual((first["selected_seq"], status), (3, "new"))
        self.publish_chain(reopened)
        self.assertEqual(reopened.select_attempt(self.run, self.attempt), (first, "existing"))

    def test_missing_accepted_verdict_prevents_selection(self):
        for r in self.accepted[:-1]:
            self.svc.publish_verdict(self.svc.judge_capture(self.run, self.attempt, r["capture_id"]))
        with self.assertRaises((BindingError, RefereeError)):
            self.svc.select_attempt(self.run, self.attempt)
        self.assertEqual(self.svc.ledger.records("selections"), [])

    def test_incidental_lower_read_limit_cannot_change_the_authoritative_winner(self):
        # A local caller with an accidentally low read cap may abort. It must not
        # publish a different score for the same sealed manifest and checker.
        for r in self.accepted:
            kwargs = {"max_candidate_bytes": 64} if r["seq"] == 3 else {}
            try:
                v = self.svc.judge_capture(self.run, self.attempt, r["capture_id"], **kwargs)
                self.svc.publish_verdict(v)
            except (RefereeError, TypeError):
                if not kwargs:
                    raise
                v = self.svc.judge_capture(self.run, self.attempt, r["capture_id"])
                self.svc.publish_verdict(v)
        selection, status = self.svc.select_attempt(self.run, self.attempt)
        self.assertEqual((selection["selected_seq"], status), (3, "new"))

    def test_incomplete_restore_of_used_identity_does_not_generate_another_key(self):
        self.publish_chain(self.svc)
        folder = self.chain.l0 / "keys"
        key_file = folder / "referee.key"
        key_file.unlink()  # Only this new test's private temporary directory.
        old_id = (folder / "referee.key_id").read_bytes()
        with self.assertRaises((RefereeError, OSError)):
            Referee(self.chain.l0)
        self.assertFalse(key_file.exists())
        self.assertEqual((folder / "referee.key_id").read_bytes(), old_id)

    def test_restored_legacy_projection_with_score_is_not_marked_clean(self):
        self.publish_chain(self.svc)
        store_api = load_sapper(fixtures.SAPPER)
        graph = self.chain.l0 / "restored-legacy-graph"
        target = store_api.Store(graph)
        target.init("review", "projection upgrade")
        note = next(n for n in self.svc.ledger.records("note-outbox") if n["candidate_seq"] == 3)
        fields = {"lab.note_key": note_key(note), "lab.run_id": note["run_id"],
                  "lab.attempt": note["attempt"], "lab.seq": note["candidate_seq"],
                  "lab.verdict": note["verdict"], "lab.objective": "24", "lab.status": "valid"}
        target.add_fact(description="verdict valid objective 24", creator="lab-referee",
                        kind="note", data=fields)
        try:
            publish_notes(self.svc.ledger, self.chain.l0, graph, store_api)
        except ProjectionError:
            self.assertNotIn(note_key(note), [r["note"] for r in self.svc.ledger.records("note-published")])
            return
        notes = [f for f in target.list_facts() if f.get("kind") == "note"]
        self.assertEqual(len(notes), len(self.accepted))
        for fact in notes:
            self.assertNotIn("lab.objective", fact["data"])
            self.assertNotIn("lab.status", fact["data"])
            self.assertNotIn("objective 24", fact["description"])
