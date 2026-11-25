"""Generate the unsigned M1-7b report from a retained M1-6 pilot L0."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import tempfile

from .audits import collect_audits, render_audits
from .evidence import load_rows
from .power import simulate_power
from .stats import analyze

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(__file__).with_name("pilot.json")
NAMES = {"bga_faithful": "BGA", "baseline_a_rkga": "RKGA", "baseline_b_lrpt": "LRPT"}
METHODS = {"stratified_signed_rank": "Wilcoxon 符号秩", "stratified_sign": "符号",
           "unavailable": "无数据"}
ENDPOINTS = {"log_ratio": "log(B/A)", "minutes": "B−A 分钟", "net_win": "A 净胜"}


def number(value, digits=4):
    return "—" if value is None else f"{value:.{digits}f}"


def interval(bounds, digits=4):
    return "—" if bounds is None else "[" + ", ".join(number(x, digits) for x in bounds) + "]"


def estimate(item, digits=4):
    return f"{number(item['estimate'], digits)} {interval(item['ci'], digits)}"


def contrast(pair):
    return f"{NAMES[pair['a']]} / {NAMES[pair['b']]}"


def feasibility(lines, stats, config):
    lines.extend(["## 可行返回率", "",
                  "| 求解器 | 计划运行 | 可行 | 算法失败 | 基础设施失败 | 分层可行率 [95% CI] |",
                  "|---|---:|---:|---:|---:|---|"])
    for solver, r in stats["feasibility"].items():
        lines.append(f"| {NAMES[solver]} | {r['planned']} | {r['valid']} | {r['algorithm_failure']} | "
                     f"{r['infra_failure']} | {estimate(r['rate'])} |")
    margin = config["noninferiority_margin_rate"]
    lines.extend(["", f"预设可行率非劣界为 A−B ≥ −{margin:.2f}。先在实例内对有效基础设施运行计率，再按固定层权汇总。"
                  "所有观测都成功时，实例 bootstrap 的区间可能退化为单点；它无法估计本批从未观察到的失败风险。", "",
                  "| A / B | 可行率差 A−B [95% CI] | 无设施故障的种子对 / 计划 | "
                  "双方可行的种子对 / 计划 | 条件比较实例 / 计划 |",
                  "|---|---|---:|---:|---:|"])
    for p in stats["pairs"]:
        d = p["denominators"]
        lines.append(f"| {contrast(p)} | {estimate(p['estimates']['feasible_delta'])} | "
                     f"{d['seed_pairs_no_infra']}/{d['seeds_planned']} | "
                     f"{d['seed_pairs_both_valid']}/{d['seeds_planned']} | "
                     f"{d['instances_both_valid_pair']}/{d['instances_planned']} |")


def effects(lines, stats):
    lines.extend(["", "## 配对效应与推断", "",
                  "A 为斜线左侧算法，B 为右侧算法，正效应表示 A 较好。"
                  "先在同一实例内保留双方均可行的同种子对，计算各自均值，再求实例 log 比值及分钟差。"
                  "1 tick = 0.1 分钟。各层内实例等权，tiny 权重 0.4、dev 权重 0.6。"
                  "百分比节省按 100 × (1 − exp(−平均 log 比值)) 换算。", "",
                  "| A / B | 平均 log(B/A) [95% CI] | 几何节省 % [95% CI] | 平均节省分钟 [95% CI] | "
                  "实例内 A12 [95% CI] |", "|---|---|---|---|---|"])
    for p in stats["pairs"]:
        e = p["estimates"]
        lines.append(f"| {contrast(p)} | {estimate(e['log_ratio'])} | {estimate(e['geometric_percent_saved'], 2)} | "
                     f"{estimate(e['minutes'], 3)} | {estimate(e['a12'], 3)} |")
    lines.extend(["", "全样本逐种子配对：一方可行则胜算法失败，两方算法失败为平；任一方基础设施失败则该对无输赢。"
                  "先在实例内计算 W/T/L 比例，再分层汇总，净胜为 W−L。"
                  "A12 限同实例内的成功种子两两比较，平局计半。", "",
                  "| A / B | 种子对原始 W/T/L | 实例净方向 W/T/L | W [95% CI] | T [95% CI] | "
                  "L [95% CI] | 净胜 [95% CI] |", "|---|---|---|---|---|---|---|"])
    for p in stats["pairs"]:
        e, d = p["estimates"], p["denominators"]
        seed_counts = "/".join(map(str, d["seed_win_tie_loss"]))
        case_counts = "/".join(map(str, d["instance_net_win_tie_loss"]))
        values = " | ".join(estimate(e[k], 3) for k in ("win", "tie", "loss", "net_win"))
        lines.append(f"| {contrast(p)} | {seed_counts} | {case_counts} | {values} |")
    lines.extend(["", "95% CI 均为逐点百分位区间。按层有放回重抽整个实例 3,000 次，"
                  "每个实例的三个算法和全部种子一起移动。以下为双侧、以实例为独立单位的检验。"
                  "非零实例至少 6 个、零差比例低于 25% 且 Bowley 偏度绝对值不超过 0.3 时采用分层符号秩检验；"
                  "平局多或分布偏斜采用分层符号检验，净胜总用符号检验。"
                  "p 值检验配对方向或对称位置的零假设；它不直接检验任意偏斜分布的算术均值。"
                  "本试点用精确符号翻转分布；功效模拟在非零实例数超过 20 时采用正态近似。"
                  "若符号参与两种检验的切换，所选 p 先乘 2，再对预设三组配对 × 三个端点整体作 Holm 校正。", "",
                  "| A / B | 端点 | 检验 | 非零实例 / 平局 | 原始 p | 路由校正后 p | Holm p |",
                  "|---|---|---|---:|---:|---:|---:|"])
    for p in stats["pairs"]:
        for key, label in ENDPOINTS.items():
            t = p["tests"][key]
            lines.append(f"| {contrast(p)} | {label} | {METHODS[t['method']]} | "
                         f"{t.get('nonzero_instances', '—')} / {t.get('ties', '—')} | "
                         f"{number(t['p_raw'], 6)} | {number(t['p_for_holm'], 6)} | {number(t['p_holm'], 6)} |")


def case_means(lines, rows, solvers):
    cases = {}
    for row in rows:
        cases.setdefault((row["stratum"], row["name"]), {}).setdefault(row["solver"], []).append(row)
    lines.extend(["", "## 实例明细", "", "每格为可行种子的平均 makespan（tick）与可行数/计划数。", "",
                  "| 层 | 实例 | BGA | RKGA | LRPT |", "|---|---|---:|---:|---:|"])
    for (stratum, name), scores in sorted(cases.items(), key=lambda item: (item[0][0] != "tiny", item[0][1])):
        cells = []
        for solver in solvers:
            sample = scores[solver]
            valid = [r["objective"] for r in sample if r["status"] == "valid"]
            value = number(sum(valid) / len(valid), 1) if valid else "—"
            cells.append(f"{value}（{len(valid)}/{len(sample)}）")
        lines.append(f"| {stratum} | {name} | " + " | ".join(cells) + " |")


def planning(lines, power):
    lines.extend(["", "## M2 的 N × R 功效规划", "",
                  "规划场景设 RKGA/BGA = 1.05，即 BGA 有预设的正向 log 效应。"
                  "从各层共同可行的三算法配对 log 目标向量估计层内的实例间、种子间协方差；"
                  "实例均值协方差扣除种子噪声，负特征值截为零。下表为目标对比 log(B/A) 的方差分量。", "",
                  "| 层 | 用于拟合的实例 | 共同可行种子向量 | 种子内自由度 | 实例间方差 | 种子间方差 |",
                  "|---|---:|---:|---:|---:|---:|"])
    for h, x in power["variance_components"].items():
        lines.append(f"| {h} | {x['fit_instances']} | {x['fit_joint_success_seed_vectors']} | "
                     f"{x['within_df']} | {number(x.get('between_log_variance'), 7)} | "
                     f"{number(x.get('within_log_variance'), 7)} |")
    if power["status"] != "ok":
        lines.extend(["", "共同重复样本不足，本批无法拟合该场景。"])
        return
    lines.extend(["", "N 为总实例数，R 为每个实例的配对种子数。每格 400 次模拟，"
                  "在各层生成相关的实例和种子效应，并重抽实例的联合失败模式；每次重跑检验选择与九项 Holm。"
                  "功效为目标 log 端点 Holm p ≤ 0.05 的比例。区间为模拟次数产生的 Wilson 95% 区间。", "",
                  "| N（tiny/dev） | R | 拒绝次数 / 模拟数 | 功效 [模拟 95% CI] | 期望方向拒绝次数 |",
                  "|---|---:|---:|---|---:|"])
    for s in power["scenarios"]:
        size = s["by_stratum"]
        lines.append(f"| {s['N']}（{size['tiny']}/{size['dev']}） | {s['R']} | "
                     f"{s['rejections']}/{s['replicates']} | {number(s['power'], 3)} "
                     f"{interval(s['mc_ci95'], 3)} | {s['rejections_in_expected_direction']} |")
    lines.extend(["", "此表以 15 个实例、每例两个种子拟合连续 log 尺度的规划模型。"
                  "模拟区间不包含试点方差估计、模型假设、整数 tick 平局和新实例分布带来的不确定性。"
                  "5% 优势被施加到两个层；tiny 若已接近共同最优，实际可达到的优势可能更小。"
                  "dev 每个 (m,L) 只有一个实例，层内实例间方差也包含配置差异。"
                  "M2 需先确定最小有意义效应及目标实例群，再选择 N 和 R；多跑种子无法替代增加独立实例。"])


def render(rows, config, audit, stats, power):
    sealed = sorted(r["deadline_ms"] for r in rows if r["deadline_ms"] is not None)
    gaps = [y - x for x, y in zip(sealed, sealed[1:])]
    events = sorted((t, change) for r in rows if r["sealed_ms"] is not None and r["close_confirmed_ms"] is not None
                    for t, change in [(r["sealed_ms"], 1), (r["close_confirmed_ms"], -1)])
    active = peak = 0
    for _, change in events:
        active += change
        peak = max(active, peak)
    if peak > 3 or (gaps and min(gaps) < 75):
        raise ValueError("sealed execution windows exceed the pilot concurrency or minimum deadline spacing")
    outcomes = {state: sum(r["outcome_state"] == state for r in rows)
                for state in sorted({r["outcome_state"] for r in rows})}
    outcome_text = ", ".join(f"{k}={v}" for k, v in outcomes.items())
    identity = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    lines = ["# M1-7b · 三种调度算法的开发试点比较（非签署）", "",
             "**这是探索性小批，不足以支持任何确认性结论。** "
             "同一批 6 个 tiny-v1.1 与 9 个 GeneratorSpec v1 dev 实例，对每个算法配对运行种子 101、202。"
             "dev 只含 n=6，各 (m,L) 组合一个生成器 seed=0 实例。三个算法均按 D-008 计时，BGA 用论文忠实版。"
             "LRPT 为确定性规则，两个种子用于协议配对，分析单位仍是实例。", "",
             "## 数据来源与调度", "",
             f"共 {len(rows)} 个子运行，{stats['n_instances']} 个独立分析单位。仅从私有 L0 读取已发布记录。"
             "逐一核对预期实例、规则、算法 bundle、种子、封存预算、裁判签名与生产选胜结果。"
             f"共 {sum(r['accepted_count'] for r in rows)} 份已收候选，"
             f"{sum(r['signed_verdict_count'] for r in rows)} 份已签发判定。"
             f"分数取选中判定的整数 objective。Runner 终态为 {outcome_text}。", "",
             "agy 的 `solvers.baselines.compare_docker` 增加 `--l0 DIR` 留存入口，将该模式的排程交给 lab.compare；原临时模式沿用原调度。留存模式保持原 90 个子运行身份。固定 C3、10 秒墙钟、150 ms 关闭容差。"
             "同实例同种子的三种算法交错派发，块与块内顺序按固定种子随机化，封存时以 100 ms 为相邻 D 的排程目标。"
             f"在场执行窗口实测最多重叠 {peak} 个；{len(gaps)} 个相邻封存截止的间距最小 "
             f"{min(gaps) if gaps else '—'} ms、中位 {median(gaps) if gaps else '—'} ms。"
             f"其中 {sum(96 <= gap <= 120 for gap in gaps)} 个间距在 96–120 ms，其他间距随作业就绪时间变化。"
             "自然完成的短作业会提早释放槽位。", "",
             "分析配置在读取本批目标前冻结，见 [pilot.json](../../lab/compare/pilot.json)。"
             f"按 run ID 排序的验证行 SHA-256 为 `{sha256(identity).hexdigest()}`。"
             "仓库外的私有账本位于 `~/.sapper-lab/l0/m1-7-pilot/`；报告生成器以只读方式处理已有发布。", ""]
    primary = stats["pairs"][0]
    saving = primary["estimates"]["minutes"]
    adjusted = [t["p_holm"] for pair in stats["pairs"] for t in pair["tests"].values()
                if t["p_holm"] is not None]
    rejected = sum(p <= config["location_test"]["alpha"] for p in adjusted)
    lines[3:3] = ["", f"预设首项配对为 BGA 与 RKGA。双方有共同可行种子的实例共 "
                   f"{primary['denominators']['instances_both_valid_pair']} 个；"
                   f"BGA 的分层平均节省为 {number(saving['estimate'], 3)} 分钟，"
                   f"逐点 95% 区间为 {interval(saving['ci'], 3)}。"
                   f"{len(adjusted)} 项可计算的配对检验中，Holm 校正后有 {rejected} 项达到 α=0.05。"]
    feasibility(lines, stats, config)
    effects(lines, stats)
    case_means(lines, rows, config["solvers"])
    planning(lines, power)
    paper_source = audit["table6"].get("sources", [])
    table_snapshot = ("本批 M1-7a 输入可从提交 `cbb9381` 取回。"
                      if any(source["sha256"] == "8247e681b8704f943239043bb1b899ca3ae9bd5cda0a6f60b32966f03e567a27"
                             for source in paper_source) else "")
    lines.extend(["", render_audits(audit).strip(), "", "## 复跑与复算", "",
                  "从项目根目录执行。第一条命令用一个全新的仓库外目录重跑 Docker 小批；"
                  "随后从本次已留存的同一份 L0 独立生成和比对报告。"
                  "使用相同版本的 pilot 配置和论文输入。M1-7a 已合入时文件在仓库的标准目录；"
                  f"若其数据在另一工作树，将 paper 指向含上述 SHA-256 文件的目录。{table_snapshot}", "",
                  "```sh", "PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python",
                  '"$PY" -B -m solvers.baselines.compare_docker --wall-seconds 10 --max-workers 3 \\',
                  '  --l0 "$HOME/.sapper-lab/l0/m1-7-replay" --out /tmp/m1-7-driver.json',
                  *(["paper=packages/scheduling/derived/paper_tables"] if paper_source else []),
                  '"$PY" -B -m lab.compare --l0 "$HOME/.sapper-lab/l0/m1-7-pilot" '
                  + ('--paper-tables "$paper" ' if paper_source else '') + '--out /tmp/m1-7.md',
                  "cmp /tmp/m1-7.md docs/reports/M1-7.md", "```", ""])
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--l0", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--paper-tables", type=Path, help="directory containing M1-7a paper data")
    a = p.parse_args()
    if a.out.resolve().is_relative_to(a.l0.resolve()):
        p.error("write the unsigned report outside the read-only L0")
    rows = load_rows(a.l0)
    config = json.loads(CONFIG.read_bytes())
    report = render(rows, config, collect_audits(ROOT, a.paper_tables),
                    analyze(rows, config), simulate_power(rows, config))
    # Replace, rather than truncate, the destination only after a complete render.
    with tempfile.NamedTemporaryFile(dir=a.out.parent, delete=False) as output:
        temporary = Path(output.name)
    try:
        temporary.write_bytes(report.encode("utf-8"))
        os.replace(temporary, a.out)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
