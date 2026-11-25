# M0 Small-Batch Pilot (`experiments/m0-pilot`)

Reproducible end-to-end M0 pilot running BGA (`decoder="faithful"`, D-003) through the unmodified production stack:

- `lab.runner.Runner` (WP8) + `lab.runner.docker_backend.DockerBackend` (WP8b/WP8c)
- `lab.sandbox` (`sapper-lab-solver:v1`, WP2/WP2b)
- `lab.referee.Referee` production entrypoints (`judge_capture`, `publish_verdict`, `select_attempt`, WP9/WP9b/WP9c)
- `lab.notes.publish_notes` into a temporary fresh sapper fact graph (WP10/D-002)

## Usage

```bash
python3 experiments/m0-pilot/run_pilot.py
# Or using the repository virtualenv:
.venv/bin/python experiments/m0-pilot/run_pilot.py
```

- L0 (`0700`) and the temporary sapper graph are created outside the git repository and removed on exit.
- Sanitized pilot measurements are written to `experiments/m0-pilot/results.json`.
- Full analysis and API/usability issue log are in `docs/reports/WP15.md`.
