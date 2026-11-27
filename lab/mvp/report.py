"""MVP study report: report.md (for people) and report.json (for machines), both rebuilt from the stage ledger."""
from __future__ import annotations

import difflib
import json
from pathlib import Path

from .study import StudyRoot, baseline_files

MAX_DIFF_LINES = 400
CONCLUSIONS = {"supported": "支持（supported）", "not_supported": "不支持（not_supported）",
               "inconclusive": "无法判定（inconclusive）", "no_candidate": "席位没有交付候选（no_candidate）"}


def _short(d):
    return (d or "")[:19] + "…" if d else "—"


def code_diff(sr: StudyRoot, seat: dict) -> tuple[str, dict]:
    base = baseline_files()
    cand = sr.get_files(seat["files"]) if seat.get("files") else {}
    lines, stats = [], {"added": 0, "removed": 0, "files_changed": []}
    for rel in sorted(set(base) | set(cand)):
        a = base.get(rel, b"").decode("utf-8", "replace").splitlines(keepends=True)
        b = cand.get(rel, b"").decode("utf-8", "replace").splitlines(keepends=True)
        if a == b:
            continue
        stats["files_changed"].append(rel)
        for line in difflib.unified_diff(a, b, f"baseline/{rel}", f"candidate/{rel}"):
            lines.append(line if line.endswith("\n") else line + "\n")
            if line.startswith("+") and not line.startswith("+++"):
                stats["added"] += 1
            elif line.startswith("-") and not line.startswith("---"):
                stats["removed"] += 1
    text = "".join(lines[:MAX_DIFF_LINES])
    if len(lines) > MAX_DIFF_LINES:
        text += f"... ({len(lines) - MAX_DIFF_LINES} more diff lines omitted)\n"
    return text, stats


def build(sr: StudyRoot, doc: dict, pre: dict) -> dict:
    seat = sr.stage("seat") or {}
    evaluated = sr.stage("evaluated")
    result = json.loads(sr.ledger.get(evaluated["result"])) if evaluated else None
    diff, stats = code_diff(sr, seat) if seat.get("accepted") else ("", {})
    return {
        "schema": "lab/mvp-report@1",
        "study": doc["study"], "mode": doc["mode"], "claim": doc["claim"],
        "study_doc": pre["study_doc"], "holdout_preregistration": pre["holdout_preregistration"],
        "commitment": pre["commitment"], "rule": doc["rule"],
        "seat": {k: seat.get(k) for k in ("accepted", "usage", "base_digest", "freeze", "events", "seat_error")},
        "code_change": stats, "code_diff": diff,
        "holdout": sr.stage("derived"),
        "evaluation": result,
        "conclusion": (sr.stage("concluded") or {}).get("conclusion"),
        "decision": (sr.stage("concluded") or {}).get("decision"),
        "retirement": sr.stage("retired"),
    }


def render(rep: dict) -> str:
    out = [f"# MVP 研究报告 · {rep['study']}", "",
           f"**结论：{CONCLUSIONS.get(rep['conclusion'], rep['conclusion'])}**　模式：`{rep['mode']}`", "",
           "## 预登记", f"- 主张：{rep['claim']}",
           f"- 研究文件摘要：`{rep['study_doc']}`（holdout claim 绑定此摘要）",
           f"- holdout 预登记：`{rep['holdout_preregistration']}`",
           f"- 种子承诺：`{rep['commitment']}`",
           f"- 判定规则：`{rep['rule'].get('id', '—')}`", "",
           "## 席位开发"]
    seat = rep["seat"]
    if seat.get("seat_error"):
        out.append(f"- 席位阶段出错（按预登记的 no_candidate 条款收尾，holdout 未派生）：`{seat['seat_error']}`")
    out += [f"- 交付被验收：{seat.get('accepted')}", f"- 用量：`{json.dumps(seat.get('usage'), ensure_ascii=False)}`",
            f"- 起始 BGA bundle：`{_short(seat.get('base_digest'))}`；冻结回执：`{_short(seat.get('freeze'))}`"]
    if rep["code_change"]:
        c = rep["code_change"]
        out += [f"- 代码改动：{len(c['files_changed'])} 个文件，+{c['added']} / −{c['removed']} 行"
                f"（{', '.join(c['files_changed']) or '无'}）", "", "```diff", rep["code_diff"].rstrip("\n"), "```"]
    if rep["holdout"]:
        out += ["", "## holdout", f"- 成员数：{rep['holdout']['count']}；批次：`{rep['holdout']['batch']}`"]
    ev = rep["evaluation"]
    if ev:
        out += ["", "## 配对评测", "", "| 实例 | 种子 | 候选 | 基线 | Δ |", "|---|---:|---|---|---:|"]
        for p in ev.get("pairs", []):
            c, b = p.get("candidate", {}), p.get("baseline", {})
            co, bo = c.get("objective"), b.get("objective")
            delta = co - bo if isinstance(co, int) and isinstance(bo, int) else "—"
            out.append(f"| `{str(p.get('instance'))[7:19]}` | {p.get('seed')} | {c.get('status')} {co if co is not None else ''} "
                       f"| {b.get('status')} {bo if bo is not None else ''} | {delta} |")
        if ev.get("infra_failures"):
            out.append(f"\ninfra_failure：{len(ev['infra_failures'])} 个")
    if rep["decision"]:
        out += ["", "## 判定", "```json", json.dumps(rep["decision"], ensure_ascii=False, indent=2), "```"]
    if rep["retirement"]:
        r = rep["retirement"]
        out += ["", "## 公开与复核", f"- 公开文件：`release/{r['release']}`（`{r['release_sha256']}`）",
                f"- 离线复核：承诺可打开，重派生得到同一批 {r['verify']['count']} 个实例（`{r['verify']['batch']}`）",
                "- 任何人可复核：",
                f"  `bin/lab mvp verify --release <公开文件> --preregistration {rep['holdout_preregistration']}`"]
    return "\n".join(out) + "\n"


def write_report(sr: StudyRoot, doc: dict, pre: dict) -> dict:
    rep = build(sr, doc, pre)
    md = sr.root / "report" / "report.md"
    js = sr.root / "report" / "report.json"
    md.write_text(render(rep), encoding="utf-8")
    js.write_text(json.dumps(rep, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return {"markdown": str(md), "json": str(js)}
