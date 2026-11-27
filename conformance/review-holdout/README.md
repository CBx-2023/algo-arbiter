# R21 holdout adversarial suite (`conformance/review-holdout/`)

Independent review of `lab/holdout/` (M2-0a). Findings and their IDs: `docs/discussion/r21-holdout-review.md`.

- Every L0 is a fresh `mktemp` directory outside the repository; salts are throwaway test salts.
  Nothing reads `~/.sapper-lab/`, nothing uses the network or Docker.
- **GREEN** tests check properties that hold today (gate binding, SIGKILL / ENOSPC / concurrency
  convergence, no salt in refusals or CLI output, seat-side unreachability through the real daemon
  socket, verify rejecting semantic tampering).
- **RED** tests are minimal counterexamples for open findings. The first review's RED tests
  (R21-M1..M3, S1..S6) pass on `holdout-fix`. The re-verification adds three open ones in
  `test_fix_review.py` (R21-N1..N3); `ci.py` (run by `ci/check.sh`) requires every other test to
  pass and these three to fail exactly as documented until they are fixed.

```sh
PY=/path/to/venv/bin/python
"$PY" -B -m unittest discover -s conformance/review-holdout -p 'test_*.py' -v   # all, incl. RED
"$PY" -B conformance/review-holdout/ci.py                                          # CI gate
```
