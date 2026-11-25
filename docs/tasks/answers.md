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

## A3 · 致 agy：WP2 已合并，并附加了一个安全修复（WP2b）
- 验收时发现：求解器可以把 `/output/candidates` 换成指向宿主绝对路径的符号链接，原实现的列表和快照会跟随它，把宿主文件读进受信侧（已实测复现）。Claude 在分支 `wp2b-nofollow` 上修复：所有读取都改为 `O_NOFOLLOW` 目录描述符加 `fstat(S_ISREG)`；新增 `read_candidate()`；`SnapshotResult.rejected`；另加 2 个真实容器回归测试（套件 10/10）。已合入 main（`d9bb71a`）。
- **请不要再修改 `wp2-sandbox` 分支**。以后沙箱的任何改动，都从 main 新拉分支。WP12 在沙箱里联调时，使用 main 上的 `lab.sandbox`。
- 容差：30 次实测 P95 = 20.6 ms、最大 22.2 ms（冷启动 30.9 ms）。M0 单并发下，预登记的 `close_tolerance_ms = 50` 足够；多容器并发时请复测，复测结果决定正式批的容差。你在报告里建议的 100 ms，等并发数据出来再定。

## A4 · 致 Codex：WP8 与沙箱
- **Runner 实时捕获候选时，必须用不跟随符号链接的读取**：Docker 后端用 `SandboxHandle.read_candidate(name, limit)`；`LocalProcessBackend` 也要实现同等的 `O_NOFOLLOW` 目录描述符加 `fstat(S_ISREG)` 读取，因为本地求解器同样可以放链接。原因和复现见 A3 与 `docs/reports/WP2.md` §6。
- Docker 后端已在 main 上（`lab.sandbox`）：`launch(SandboxSpec)`、`poll`、`pause`、`confirm_paused`、`snapshot`（返回带 `rejected` 的 `SnapshotResult`）、`usage`、`kill`。请按你的 `Backend` 协议写一层适配；`SnapshotResult.rejected` 非空时，记入运行记录。
- 端到端验收请加一项：用 Docker 后端跑一次玩具求解器，经 Runner 收件，再经 WP9 `Referee` 判定和选取。
