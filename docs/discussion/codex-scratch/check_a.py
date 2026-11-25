"""Reproduce Table A.2 from the typeset data. Times in integer tenths of a minute."""
from pathlib import Path
from decimal import Decimal
import re
import subprocess

root = Path(__file__).resolve().parents[3]
pdf, = root.glob("2024_Ding*.pdf")
page = subprocess.check_output(["pdftotext", "-layout", "-f", "17", "-l", "17", str(pdf), "-"], text=True)
a1, a2 = page.split("The real case shown", 1)
def ticks(s):
    v = 10 * Decimal(s)
    assert v == int(v)
    return int(v)
matrix = [list(map(ticks, v[1:])) for line in a1.splitlines()
          if len(v := line.split()) == 10 and re.fullmatch(r"[0-8]", v[0])]
rows = {}
for line in a2.split("References")[0].splitlines():
    fields = line.split()
    if len(fields) not in (8, 12) or not all(re.fullmatch(r"\d+(?:\.\d+)?", x) for x in fields):
        continue
    for j, k, tp, cp in zip(*[iter(fields)]*4):
        assert int(j) not in rows
        rows[int(j)] = (int(k), ticks(tp), ticks(cp))
assert len(matrix) == 9 and sorted(rows) == list(range(1, 42))
assert all(matrix[i][j] == matrix[j][i] for i in range(9) for j in range(9))
prev = simple = weighted = total_proc = total_travel = last_observed = 0
print("j simple modeled published residual_increment_from_simple (minutes)")
for j in sorted(rows):
    k, proc, observed = rows[j]
    travel = matrix[prev][k]
    total_proc += proc
    total_travel += travel
    simple += travel + proc
    # Hypothesis: four inbound accounting units for the batch, three outbound.
    multiplier = 4 if k == 8 else 3 if prev == 8 else 1
    weighted += multiplier * travel + proc
    print(j, simple/10, weighted/10, observed/10, (observed-last_observed-proc-travel)/10)
    assert weighted == observed
    prev, last_observed = k, observed
print("TP, single travel, single total, weighted total:", total_proc/10, total_travel/10, simple/10, weighted/10)
