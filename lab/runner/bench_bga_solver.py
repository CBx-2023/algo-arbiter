"""Solver-side harness for the 10s heavy-load measurement; executed in the sandbox."""

import json
from pathlib import Path

from solvers.bga.bga import BGAConfig, BGASolver
from solvers.bga.cli import atomic_write_bytes
from solvers.bga.model import Problem, jcs_bytes, load_json_bytes


def run(source, out):
    inputs = [
        load_json_bytes((source / (name + ".json")).read_bytes())
        for name in ("instance", "rules", "params")
    ]
    instance, rules, params = inputs
    solver = BGASolver(
        Problem.from_dicts(instance, rules), BGAConfig.from_params(params["params"])
    )
    candidates = out / "candidates"
    candidates.mkdir(exist_ok=True)
    seq = 0
    with (out / "progress.jsonl").open("w", buffering=1) as progress:

        def record(event, obj, fe, iteration, elapsed):
            print(
                json.dumps(
                    dict(
                        event=event,
                        objective=obj,
                        fe=fe,
                        iteration=iteration,
                        elapsed_s=elapsed,
                    )
                ),
                file=progress,
            )

        def improvement(obj, schedule, fe, iteration, elapsed):
            nonlocal seq
            seq += 1
            atomic_write_bytes(candidates / f"cand_{seq:05d}.json", jcs_bytes(schedule))
            record("improvement", obj, fe, iteration, elapsed)

        def iteration(n, obj, fe, elapsed):
            record("iteration", obj, fe, n, elapsed)

        result = solver.solve(
            seed=params["seed"],
            wall_seconds=None,
            on_improvement=improvement,
            on_iteration=iteration,
        )
        print(
            json.dumps(
                dict(event="returned", stop_reason=result.stop_reason, fe=result.fe)
            ),
            file=progress,
        )


if __name__ == "__main__":
    run(Path("/input"), Path("/output"))
