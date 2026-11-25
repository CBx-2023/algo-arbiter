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


def render_audits(result):
    """Return the external-diagnostics section of the unsigned report."""
    table = result["table6"]
    lines = ["## 论文外部诊断", "", "### ① Table 6 与 §5.3.4", ""]
    if table["status"] == "pending_m1_7a":
        lines.append("本次生成时尚无 M1-7a 的双录数据。27 行复算及四列与正文的差值待核验；"
                     "设计文档预期约 0.35 分钟的差值。合成用例只用于检验算法。")
    elif table["status"] == "recomputed":
        lines.extend([
            (f"以 M1-7a 的 {table['row_count']} 个配置等权，分别重算各算法的行均值。"
             "末列为重算均值减 §5.3.4 正文均值，单位均为分钟。"),
            "",
            "| 算法 | 重算均值 | 表底原值 | 与表底在印刷精度上一致 | 正文原值 | 重算减正文 |",
            "|---|---:|---:|:---:|---:|---:|",
        ])
        for name, row in table["algorithms"].items():
            match = "是" if row["footer_matches"] else "否"
            lines.append(f"| {name} | {row['mean_6dp']} | {row['footer']} | {match} | "
                         f"{row['prose']} | {row['mean_minus_prose_6dp']} |")
        gaps = {row["footer_minus_prose"] for row in table["algorithms"].values()}
        if len(gaps) == 1:
            lines.extend(["", f"表底印刷值减正文原值，四列均为 {next(iter(gaps))} 分钟。"])
        for source in table.get("sources", []):
            lines.extend(["", f"Table 6 见期刊第 344 页，正文 §5.3.4 见第 346 页。"
                          f"转录文件 SHA-256 为 `{source['sha256']}`。"
                          f"[M1-7a 逐格出处](../../{source['path']})"])
    else:
        raise ValueError("unexpected Table 6 audit status")
    fig = result["fig8"]
    q = fig["paper_reported_batch_quantities"]
    cross = "+".join(str(v) for v in q["cross_layout"])
    circle = "+".join(str(v) for v in q["circle_layout"])
    lines.extend([
        "", "### ② Fig. 8", "",
        (f"M1-4 已登记的论文 §5.4 批量为 cross {cross} = **{q['cross_sum']}**、"
         f"circle {circle} = **{q['circle_sum']}**，相差 **{fig['difference']}**。"
         f"逐作业数量无法从图中读出。[M1-4 原始审计](../../{FIG8.as_posix()})"),
        "", "以上两项仅用于外部诊断。小批比较、功效模拟和生成器参数均独立于论文表格。",
    ])
    return "\n".join(lines)


MEANS = {"imoead_mu": "IMOEA/D", "mcoga_mu": "MCO-GA", "iga_mu": "IGA", "bga_mu": "BGA"}


def _reported_table6(document):
    if (document["schema"] != "fsp-bpm-lb-t/paper-tables@1"
            or document["data_class"] != "paper_reported"
            or document["usage_restriction"] != "external_diagnostic_only_not_for_generator_fitting"):
        raise ValueError("expected M1-7a paper-reported external diagnostics")
    table = document["table_6"]
    labels = table["column_labels"]

    def means(cells, label):
        result = {}
        for key, name in MEANS.items():
            cell = cells[key]
            location = cell["provenance"]
            if (location["table"], location["row"], location["col"], location["pdf_page"],
                location["journal_page"]) != ("Table 6", label, labels[key], 12, 344):
                raise ValueError(f"misbound Table 6 provenance for {label}/{name}")
            result[name] = cell["value"]
        return result

    rows = []
    for row in table["rows"]:
        n, m, loops = row["n"], row["m"], row["L"]
        if row["config"] != f"{n}x{m}x{loops}":
            raise ValueError("Table 6 row label does not match its configuration")
        rows.append((n, m, loops, means(row["cells"], row["config"])))
    footer_raw = means(table["printed_average_row"]["cells"], "Average")
    # JSON numeric literal 221.0 need not retain the final zero in 221.00.
    # Table 6 prints each mean to two decimals.
    footer = {k: format(_number(v), ".2f") for k, v in footer_raw.items()}
    if any(_number(footer[name]) != _number(value) for name, value in footer_raw.items()):
        raise ValueError("unexpected precision for a Table 6 printed footer")
    prose_records = document["section_5_3_4_prose"]["reported_averages"]
    prose = {}
    for key, name in MEANS.items():
        cell = prose_records[key]
        loc = cell["provenance"]
        if (loc["section"], loc["field"], loc["pdf_page"], loc["journal_page"]) != (
                "5.3.4", f"average_objective.{key}", 14, 346):
            raise ValueError(f"missing §5.3.4 provenance for {name}")
        prose[name] = cell["value"]
    return audit_table6(rows, footer, prose)


def collect_audits(repo_root, paper_tables_dir=None):
    """Consume M1-7a transcribed cells, or mark item ① pending when that input is absent."""
    root = Path(repo_root)
    directory = Path(paper_tables_dir) if paper_tables_dir is not None else root / TABLES
    table_file = directory / "tables_6_7_8.json"
    if not table_file.exists():
        if paper_tables_dir is not None:
            raise FileNotFoundError(f"explicit paper tables directory is missing {table_file}")
        table = {"status": "pending_m1_7a", "expected_directory": TABLES.as_posix()}
    else:
        raw = table_file.read_bytes()
        table = _reported_table6(json.loads(raw, parse_float=Decimal))
        table["sources"] = [{"path": (TABLES / table_file.name).as_posix(),
                             "sha256": sha256(raw).hexdigest()}]
    return {"table6": table, "fig8": audit_fig8(root / FIG8)}
