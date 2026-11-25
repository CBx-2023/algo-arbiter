# tiny-v1

Six public, hand-authored `ding-m0` inputs. The dimensions below count jobs × route operations **per job**. All times are integer ticks of 0.1 min. These fixtures test scheduling semantics, not industrial facility performance. Nothing is drawn from the paper's tables, a hidden instance pool or a random seed.

| Instance | Size | What it exercises | Feasible upper bound (ticks) | Invalid witness |
|---|---:|---|---:|---|
| odd-pair | 2×2 | A cross batch with unequal process times, real load 1+2 and a virtual unit | 10 | Overlong batch |
| buffer-detour | 2×2 | Jobs cross two discrete machines; a direct cost of 3 exceeds a detour of 1+1 | 8 | Incorrect process duration |
| same-machine | 2×3 | Consecutive operations on one device and terminal unloading to make space | 8 | Missing clearance |
| four-ops | 2×4 | Explicit zero-duration initial and final buffer operations | 10 | Transport belongs to the other job |
| circle-unload | 2×2 | Circle capacity 4; real loads 3 and 2; quantity-scaled travel and a virtual departure between batches | 15 | Missing virtual unload and overlapping batches |
| batch-window | 3×3 | Three real lots of quantity 2 compete for a capacity-4 batch machine | 10 | A batch begins before its last member arrives |

All six instance JSONs, the two frozen rules objects, feasible/infeasible witnesses and expected results are individually pinned by the release. Each negative was designed to test the listed condition. The legal witness bounds have been recomputed; they are not certified optima. No BKS, lower bound, exact proof or paper result is claimed. Repeating an instance under other rules requires a distinct reference entry. These cases do not estimate solver quality across a distribution.
