# R21 holdout adversarial suite (`conformance/review-holdout/`)

Independent review of `lab/holdout/` (M2-0a). Findings and their IDs: `docs/discussion/r21-holdout-review.md`.

- Every L0 is a fresh `mktemp` directory outside the repository; salts are throwaway test salts.
  Nothing reads `~/.sapper-lab/`, nothing uses the network or Docker.
- **GREEN** tests check properties that hold today (gate binding, SIGKILL / ENOSPC / concurrency
  convergence, no salt in refusals or CLI output, seat-side unreachability through the real daemon
  socket, verify rejecting semantic tampering).
- **RED** tests are minimal counterexamples for open findings (R21-M1..M3, R21-S1..S6). They fail
  on the reviewed code and should turn GREEN once fixed. The suite is therefore not wired into
  `ci/check.sh` yet.

```sh
PY=/path/to/venv/bin/python
"$PY" -B -m unittest discover -s conformance/review-holdout -p 'test_*.py' -v
```
