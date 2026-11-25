# M0 Independent Acceptance Adversarial Suite (`conformance/review-m0`)

Adversarial contract assertions written for the independent M0 acceptance review (`docs/discussion/r16-agy-m0.md`) and updated for the M0 sign-off round (`docs/discussion/r19-agy-m0-signoff.md`, aligned with D-007).
Following the `conformance/review-wp9/` convention: **every test asserts an expected M0 contract property** (any failure is an unfixed defect or regression against the public CLI or public `lab.*` APIs).

## Scope & Recusal
- Uses **only** public CLI commands (`bin/lab` / `python -m lab.cli`) and public `lab.*` APIs in disposable `0700` temporary L0 directories; leaves zero containers and zero temporary directories on exit.
- Covers C3–C7 adversarial regressions (including all r16 findings F1–F7), D-007 next-attempt rules, and `bin/lab` CLI / `m0 accept` gate checks.
- **Explicit recusal**: WP2 (`lab/sandbox`) was implemented by agy; container-level sandbox isolation in C6 is explicitly excluded here and independently verified by Codex (`r18-codex-m0-sandbox.md`).

## Run

```bash
PY=/path/to/venv/python
"$PY" -B -m unittest discover -s conformance/review-m0 -p "test_*.py" -v
```
