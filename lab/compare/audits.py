"""External diagnostics for DESIGN §6.3 items 1–2; never used to fit pilot results."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from itertools import product
import json
from pathlib import Path


TABLES = Path("packages/scheduling/derived/paper_tables")
FIG8 = Path("packages/scheduling/derived/fig8/fig8_bars.json")
GRID = set(product((6, 10, 15), (3, 6, 10), (1, 2, 5)))


def _number(raw):
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid paper cell {raw!r}") from exc
    if not value.is_finite():
        raise ValueError("paper cell must be finite")
    return value


def audit_table6(rows, footer, prose):
    """Recompute four mean columns from (n,m,L,means) rows, preserving printed precision."""
    columns = sorted(footer)
    if len(columns) != 4 or set(prose) != set(columns):
        raise ValueError("Table 6 footer and §5.3.4 must supply the same four algorithms")
    cells = {}
    for n, m, loops, means in rows:
        key = n, m, loops
        if key in cells or key not in GRID or set(means) != set(columns):
            raise ValueError("duplicate or unexpected Table 6 row/columns")
        cells[key] = {alg: _number(means[alg]) for alg in columns}
    if set(cells) != GRID:
        raise ValueError("expected the complete 27-configuration Table 6 grid")

    comparison = {}
    for alg in columns:
        total = sum(row[alg] for row in cells.values())
        mean = total / len(cells)
        printed, stated = _number(footer[alg]), _number(prose[alg])
        rounded = mean.quantize(Decimal(1).scaleb(printed.as_tuple().exponent), rounding=ROUND_HALF_UP)
        comparison[alg] = {
            "sum": str(total), "mean_6dp": format(mean, ".6f"),
            "mean_at_footer_precision": str(rounded), "footer": str(printed),
            "prose": str(stated), "footer_matches": rounded == printed,
            "footer_minus_prose": str(printed - stated),
            "mean_minus_prose_6dp": format(mean - stated, ".6f"),
        }
    return {"status": "recomputed", "row_count": len(cells), "algorithms": comparison}


def audit_fig8(path):
    """Quote M1-4's recorded quantities and limitation without reinterpreting the figure."""
    raw = Path(path).read_bytes()
    data = json.loads(raw)
    if data["schema"] != "fsp-bpm-lb-t/fig8-bars@1":
        raise ValueError("unexpected Fig. 8 audit schema")
    audit = data["design_6_3_item2_audit"]
    quantities = audit["paper_reported_batch_quantities"]
    checks = audit["readable_from_pixels"]["algebraic_consistency_checks"]
    return {
        "status": "cited", "path": FIG8.as_posix(), "sha256": sha256(raw).hexdigest(),
        "claim_reference": audit["claim_reference"],
        "paper_reported_batch_quantities": quantities,
        "difference": checks["total_sum_discrepancy"],
        "mutually_consistent": checks["mutually_consistent"],
        "individual_q_readable_from_pixels": audit["unreadable_from_pixels"]["individual_q_readable_from_pixels"],
    }
