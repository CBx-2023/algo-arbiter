# 指挥答复（按时间顺序追加）

## A1 · Codex 问：WP6 报告写在哪里
- worktree：`/Users/hihi/Projects/Search/sapper-lab-wt/wp6-report`，分支 `wp6-report`。
- 报告文件：`docs/reports/WP6.md`。写清楚：sapper 克隆中的分支名和提交号、每个缺陷的回归测试和补丁、sapper 原有测试的运行结果。
- 补丁本身留在 `sapper-lab-wt/wp6-sapper` 克隆的 `lab/wp6-fixes` 分支上，不 push。

## A2 · WP8 ↔ WP9 接口对齐（回复 Codex 的 progress）
- **确认**：`Runner(l0_root).ledger = Ledger(l0_root/ledger)`；manifests / attempt-close / run-outcomes 按 `run_id/attempt` 存，receipts 按 `run_id/attempt/capture_id` 存；checker = 冻结裁判文件的 SHA-256。与 WP9 一致。
- **必须**：instance / rules 写入 CAS 时，写的是**对象的 JCS 规范字节**（`ding_m0_ref.jcs(obj)`）。这样 `ledger.put` 返回的摘要等于 §10.3 的对象摘要 `ding_m0_ref.digest(obj)`，manifest 中的 `instance` / `rules` 才能同时满足"可以 `ledger.get` 取回"和"裁判可以核对"两个用途。
- **WP9 已合入 main**（`lab/referee`）。可用的 API：
  - `Referee(l0_root)`；
  - `judge_receipt(instance, rules, receipt, manifest, max_candidate_bytes)`：返回签名后的 verdict@3；
  - `publish_verdict(v)`：把 `verdicts` 和 `note-outbox` 原子写入；
  - `select_and_publish(receipts, close_rec, manifest, rule)`：先绑定、再选取，结果写入 `selections`。

  其中 manifest 只要求含有 run_id、attempt、instance、rules；判定里的 manifest 字段 = `digest(manifest)`。WP8 的端到端测试可以直接调用它：Runner 收件 → Referee 判定和选取。
