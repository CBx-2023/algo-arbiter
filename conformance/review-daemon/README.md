# R-DAEMON Adversarial Suite (`conformance/review-daemon/`)

Independent pre-M1-10 adversarial review suite for `lab/daemon/` (see `docs/discussion/r20-agy-daemon.md`).

## Convention
Matching `conformance/review-wp9/` and `conformance/review-m0/`:
- **Public interfaces only**: every test drives `python -B -m lab.daemon.server` and `lab.daemon.client` over real Unix domain sockets (plus real `DockerBackend` runs on `tiny-v1.1` and `GeneratorSpec v1 dev`). No internal daemon state is mutated directly.
- **No duplication**: does not duplicate `conformance/claude-probes/daemon/` or existing `lab/daemon/tests/` assertions.
- **GREEN** tests confirm security, isolation, resource-limit, timing, and crash-replay properties that hold today.
- **RED** tests are minimal reproducible counterexamples for unfixed **Must-Fix before M1-10** findings (`F2a`, `F2b`, `F3`, `F4a`, `F4b`, `F5a`, `F5b`, `F7`); they are expected to turn GREEN once fixed.

## Run
```sh
PY=/path/to/venv/bin/python
"$PY" -B -m unittest discover -s conformance/review-daemon -p 'test_*.py' -v
```
