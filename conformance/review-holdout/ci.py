"""CI entry for the R21 holdout suite (ci/check.sh).

Every test must pass, except the open RED counterexamples in KNOWN_RED (new findings of the
R21 re-verification, docs/discussion/r21-holdout-review.md section 6). They still run here and
must fail in exactly the documented way; when a fix makes one pass (or fail differently), CI
stops so the entry is removed deliberately. The two collision tests that M2-0b listed as spec
conflicts were revised by the reviewer to the spec's expectation and now simply must pass.
"""
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
KNOWN_RED = {
    # R21-N1: verify_release compares manifests with ==, so JSON true/false pass for 1/0.
    "test_fix_review.EpochReplayForgeries.test_bool_for_int_manifest_is_rejected":
        "release whose manifest digest differs from the reported batch verified",
    # R21-N2: an unisolated run poisons only its own study, not the other salts it could read.
    "test_fix_review.IsolationAcrossStudies.test_unisolated_run_poisons_every_study_in_the_l0":
        "a study whose salt an unisolated run read still derives as if undisclosed",
    # R21-N3: Holdout.runner() does not check the backend of the Runner it returns.
    "test_fix_review.FactoryReturnsIsolatedRunner.test_runner_class_cannot_swap_the_backend":
        "Holdout.runner() returned a Runner whose backend is not DockerBackend",
}


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def main():
    tests = list(flatten(unittest.defaultTestLoader.discover(str(HERE), pattern="test*.py")))
    ids = {t.id() for t in tests}
    missing = set(KNOWN_RED) - ids
    if missing or any(t.id().startswith("unittest.loader") for t in tests):
        print(f"review-holdout: discovery failed or known test missing: {sorted(missing)}", file=sys.stderr)
        return 1
    main_suite = unittest.TestSuite(t for t in tests if t.id() not in KNOWN_RED)
    result = unittest.TextTestRunner(verbosity=1).run(main_suite)
    ok = result.wasSuccessful()
    for test in (t for t in tests if t.id() in KNOWN_RED):
        outcome = unittest.TestResult()
        test.run(outcome)
        reasons = [text for _, text in outcome.failures]
        expected = KNOWN_RED[test.id()]
        if outcome.errors or len(reasons) != 1 or expected not in reasons[0]:
            print(f"review-holdout: {test.id()} no longer fails as documented ({expected!r}); "
                  "update KNOWN_RED and docs/discussion/r21-holdout-review.md section 6", file=sys.stderr)
            ok = False
    print(f"review-holdout: {main_suite.countTestCases()} passed, "
          f"{len(KNOWN_RED)} open RED counterexamples fail as documented" if ok else "review-holdout: FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
