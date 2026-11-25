# tiny-v1.1 — optimal references

The six hand-authored scheduling inputs, rules and positive/negative fixtures are unchanged from tiny-v1. This release adds exact optima from WP4 exhaustive enumeration and WP13 CP-SAT; time is measured in 0.1-minute ticks.

| Case | Original feasible upper | Optimum | Robot LB | Job chain LB | Discrete load LB |
|---|---:|---:|---:|---:|---:|
| odd-pair | 10 | 9 | 4 | 6 | 2 |
| buffer-detour | 8 | 7 | 6 | 5 | 2 |
| same-machine | 8 | 7 | 3 | 4 | 4 |
| four-ops | 10 | 7 | 6 | 5 | 2 |
| circle-unload | 15 | 14 | 10 | 8 | 0 |
| batch-window | 10 | 9 | 7 | 6 | 1 |

Each method-specific evidence file is the complete archived case record from its corresponding batch-1 evidence.json. The published optimal schedule is the enumerator witness. A fresh verification requires both solvers to prove the same score and the frozen referee to accept each witness. The batch_load_15min predicate is inapplicable on these inputs. These publicly visible tiny cases support conformance testing, not performance or generalization claims.
