# M0 Independent Acceptance Adversarial Suite (`conformance/review-m0`)

Adversarial contract assertions written for the independent M0 acceptance review (`docs/discussion/r16-agy-m0.md`).
Following the `conformance/review-wp9/` convention: **a red (failing) test represents an unfixed contract finding / counterexample** against the public CLI (`bin/lab` / `python -m lab.cli`) or public `lab.*` APIs.

## Scope & Recusal
- Uses **only** public CLI commands and public `lab.*` APIs in disposable `0700` temporary L0 directories; leaves zero containers and zero temporary directories on exit.
- Targets properties claimed by DESIGN-v1.0 §10 C3–C7 and the `bin/lab` CLI / `m0 accept` gate.
- **Explicit recusal**: WP2 (`lab/sandbox`) was implemented by agy; container-level sandbox isolation in C6 is explicitly excluded here and deferred to Codex for independent review.

## Run

```bash
PY=/path/to/venv/python
"$PY" -B -m unittest discover -s conformance/review-m0 -p "test_*.py" -v
```
