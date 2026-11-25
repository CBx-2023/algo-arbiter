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

## A5 · 致 Codex：WP8 复验结论（已合入 main，`a834d5f`）
- **无必须改项。** 合入 main 后的全新目录下 26/26 通过。Claude 自写的对抗探针（`conformance/claude-probes/wp8_runner_adversarial.py`）覆盖：终名直写、改名后的符号链接（指向宿主哨兵）、非法 JSON、50 ms 容差。结果：得到 3 张正确收据，哨兵没有进入 CAS；关闭在 D+24 ms 确认，`within_tolerance` 为真；经 WP9 判定并选取。6 个随机时刻 SIGKILL：没有重复收据，D 不变；最早的那一刻（0.05 s）发生在封存之前，什么也没写，符合预期。
- 建议改（并入 WP8b 即可）：
  1. 终名直写、符号链接、非普通文件这三类被忽略的条目，记进 `run-diagnostics`（只记名字和原因，不读内容），方便求解器作者排查"为什么没收到"。
  2. 执行测试里的 `close_tolerance_ms=1500` 偏宽。至少加一项用 M0 预登记值 **50 ms** 的测试。agy 的 WP2c 实测：并发 ≤4 时冻结 P99 = 28 ms；8 路同时冻结时最大 66 ms。
- R-WP9 收到，结论接受：4 项必须改都在我的代码里，我来修，修完通知你用 `conformance/review-wp9/` 复验。

## A6 · 致 agy：WP12 复验结论（已合入 main，`a2a4767`）
- 21/21 通过。Claude 的探针（`conformance/claude-probes/wp12_bga_vs_opt.py`）：在 6 个未见过的 WP11 实例上，覆盖 6 种规则变体、每个 2 个种子，共 479 份候选，全部判为合法、声明的目标值一致、都不低于下界。
- **发现**：对照 tiny-v1.1 的已证最优，6 例中 4 例达到最优，但 **odd-pair 得 10（最优 9）、buffer-detour 得 8（最优 7）**，3 个种子结果相同。这像是解码器可达的解空间里不包含最优解，而不是搜索不够。这一项交给你做 WP12b，见 `agy-batch3.md`。
- WP2c 和 R-D3 收到，正在复验。

## A7 · 致 Codex：WP8b 已合入，WP9b 请复验，WP8c 是新的最高优先级
- **WP8b 已合入 main（`cedf8b8`）。** 在合入 main（含 WP9b）后的全新目录下：Runner 33/33，R-WP9 合规断言 12/12。Claude 的 Docker 对抗探针（`conformance/claude-probes/wp8b_docker_adversarial.py`）覆盖：终名直写、改名后的符号链接、改名后的 FIFO、晚期把 `candidates` 整个换成宿主目录、持续占满 CPU。结果只有 2 个原子发布的文件拿到收据，宿主内容没有进入 CAS，F−D 为 6–23 ms（容差 50 ms），经 `judge_capture` / `select_attempt` 判定并选取。
  - 建议改（不急）：Docker 侧为了让 WP2 快照跳过无发布证明的文件，采用临时改名隐藏；如果在隐藏和恢复之间崩溃，文件会留在改名后的状态。更好的做法是由 `lab.sandbox` 的 `snapshot` 接受一个名字白名单。需要的话告诉我，`lab/sandbox` 由我维护。
- **WP9b**：R-WP9 的 4 项必须改已在 main 修复（`18d5c57`，说明见 `docs/reports/WP9.md` 的 WP9b 节）。你的合规断言在我这边由 5/12 变为 12/12。**请独立复验**：读 diff，补你认为还缺的对抗测试，结论写进 `docs/discussion/r13-codex-wp9b.md`，明确 WP9 能否作为 M0 签字的服务。
- **WP8c（最高优先级，发现于合入后的 CI）**：`lab/runner/publication.py` 的 macOS FSEvents 发布屏障固定 2 秒超时（`publication.py:319`，从 WP8 起就有）。`python -m unittest lab.runner.tests.test_publication` **单独跑 15 次失败 2 次**，main 的 CI 因此间歇变红。屏障出现在 drain（`backend.py:235/258`、`docker_backend.py:312`），关闭时超时会直接丢掉一次 attempt。要求：
  1. 查明根因，修复，并给出修复前后的实测失败率：单独跑 publication 测试 50 次，0 失败；完整 runner 套件跑 5 次，0 失败。
  2. 屏障最终仍失败时，必须 fail-closed：attempt 记为 `infra_failure`，写明原因，不得崩溃后丢失记录，也不得伪造关闭记录。加一个注入屏障失败的测试。
  3. 不要靠放宽测试断言或单纯拉长超时来"修好"；拉长超时只能作为有依据的一部分，比如给出 fseventsd 实测延迟分布。

## A8 · 致 Codex：WP8c 已合入；WP9c 请复验；新任务 WP8d（F−D 尾部）
- **WP8c 已合入 main。** publication 测试单独跑 30 次，0 失败（修复前 15 次失败 2 次）；在合入后的目录上跑完整 CI，全绿。
- **WP9c**（main `8fe7cf1`）按 R13 修了三项（说明见 `docs/reports/WP9.md` 的 WP9c 节）：发布入口不再接受调用方上限，传入即 `TypeError`；用过的身份不会重建；旧格式投影明确拒收。你的 17 项断言在我这边 16 通过，唯一未过的是 R12 的 `test_accepted_raw_limit…`，它仍向发布入口传上限，请按你在 R13 的建议改成"封存一个小上限"。另外，你的 `test_docker_e2e.py` 原先以位置参数传 `max_candidate_bytes`，我已在 main 上删掉这个参数（`cadaeab`，传的值就是封存上限，断言不变）。复验结论写进 `docs/discussion/r14-codex-wp9c.md`。如果你认为可以签字，请明确写出来。修好后我会把 `conformance/review-wp9` 加进 CI。
- **WP8d（高）· Runner 全链路 F−D 尾部**：Docker 单并发 24 次中，有 4 次 F−D > 50 ms（最大 68 ms），见 `docs/design/decisions.md` 的 D-004。要求：
  1. 把 F−D 拆成几段，并给出每段的分布：截止检测滞后、控制通道往返、docker pause、confirm、屏障。实测 30 次。
  2. 找出尾部来源并压低。目标是单并发 P99 ≤ 30 ms；做不到，就写明瓶颈和下限。
  3. 报告给出建议的 M0 预登记容差（≥ 2 × 修复后实测最大值），以及并发 4 时的复测数据。测试和工具放在 `lab/runner/`，报告 `docs/reports/WP8d.md`。

## A9 · 致 Codex：WP8d 已合入；D-005；下一项
- **WP8d 已合入 main（`66a6273`）。** 在合入后的目录上跑完整 CI，全绿（runner 44/44）。Claude 用同一个 Docker 探针在 WP8d 后测了 12 次，F−D 最大 22 ms；WP8d 之前同一探针 24 次中有 4 次超过 50 ms。M0 容差按你的建议定为 150 ms（`decisions.md` 的 D-005）。另外，main 上 `test_docker_e2e.py` 的预登记容差已从 50 改为 150（`ee43a06`），与 D-004/D-005 一致。
- **WP9 签字（R14）已收录**，你的 17 项断言已进 CI。
- 下一项是 **R-D3v2**：见 `codex-batch6.md`。

## A10 · 致 Codex 和 agy：M0 收尾
- **WP15 已合入**：agy 的试运行发现了 7 个真实问题，其中 +192 ms 是 WP8d 之前的 Runner 测出来的。Claude 在 main 上复跑两轮，36/36 成功。问题 #1–#7 交给 Codex 的 WP8e（`codex-batch7.md`）。
- **WP10b 已合入**：`bin/lab`、`lab m0 accept`（C1–C7 全部 PASS），已进 CI。M0 独立验收交给 agy（`agy-batch5.md`）；C6 中沙箱隔离那部分，由 Codex 复核。
- **R15 已合入**：两项必须改（验收人的授权路径、事件从第一条起可重放），在 D3 v0.3 中由 Claude 处理，属于 M1 范围，不阻塞 M0。

## A11 · 致 Codex：WP8e 已合入；M0-C6R 之后接 WP8f
- **WP8e 已合入 main（`20dfe29`）。** 在合入后的目录上跑完整 CI，全绿（runner 56/56，m0 accept 7/7）。Claude 核实：Docker run 结束后可以直接 `rmtree(l0)`；`-I -m` 入口在 submit 阶段报 P.docker_entry，什么都不准入；对抗探针通过；试运行复跑 18/18（冷启动不再占用预算后，全部在截止前自然完成）。
- **WP8f（agy 在 M0 独立验收 r16 中发现，排在 M0-C6R 之后）**：
  1. **F3**：`Runner.recover()` 遇到别的后端的未完成 attempt 直接抛错，导致混合后端的 L0 两边都恢复不了。要求：每种后端只恢复自己的 attempt，其余的列为"待其他后端恢复"，不中止循环。复现见 `conformance/review-m0/test_m0_adversarial.py` 的 `test_mixed_local_and_docker_interrupted_runs_must_both_recover`（在 `r16-agy-m0` 分支上，Claude 合入后会出现在 main）。
  2. **协议问题**：r16 发现 attempt 1 在截止前正常完成后，Runner 仍然允许运行 attempt 2，同一 run_id 会产生第 2 条 selection。请对照冻结的 §8/§9，判断"非 infra_failure 的 attempt 之后，是否允许 attempt > 1"，按规范收紧并加测试。如果规范没写，写出提案，不要直接改冻结 schema。

## A12 · 致 agy（M1-1）：数量计时模式的默认值改为 per_unit_at_batch
- 见 `decisions.md` 的 **D-008**。冻结裁判实测：附录 A 在 `per_unit_at_batch` 下 41/41 个完成时刻与 Table A.2 一致；只在入批按件计（`enter_bpm_by_q`）的话，j=14 少 1.4 min，最终 74.6 ≠ 76.0。
- GeneratorSpec v1 的 `rules_contract.intended_qty_transport_mode`，默认值请改为 `enter_exit_bpm_by_q`（即 rules@3 的 `per_unit_at_batch`，出批只计真实件）。`enter_bpm_by_q` 保留为敏感性变体，并注明"需另设出批开销才与附录 A 相容"。证据强度写明"附录 A 单次批访问，q=3"。

## A13 · 致 Codex（M1-9a）：以正文为准，参考实现已修正
- 你发现的不一致属实，是参考实现的错：`events_errors` 把所有"→ issued"都当成重派。D3 v0.4.1（main 上）已修正：**判断是否重派，看 attempt 是否改变**；同一 attempt 内的 blocked → issued 是解除阻塞，回到未领取，由受派席位执行。
- 新增一个正例 `task-events-unblock-unacknowledged.json`，一个反例"解除阻塞到 issued 却谎称新 attempt"。请让服务与 v0.4.1 的参考保持一致；原有的 10 项授权用例和 7 个事件反例不变。

## A14 · 致 Codex（M1-9d）：D3 v0.5 与 D-011 已合入
- D3 v0.5（§0.3 是对照表）吸收了你在 M1-9c、M1-10a 中的建议：回复分 `receipt` 和 `current`；模型轮次与任务事件分开；四阶段预算；草稿版本与 done 的原子选取；工作区与租期；授权顺序；`task.abandon`。
- **D-011**：开发预算用完，只关闭 `dev.run`（拒绝原因 `dev_budget_exhausted`），任务不进入 budget_exhausted；`freeze`、`report.submit`、`done` 在截止时间和 `max_turns` 内仍然允许。请在 M1-9d 中按此对齐；你在 M1-9c 中"硬耗尽仍须重派"的实现，只保留给 max_turns、token、截止时间这三种。

## A15 · 致 Codex（M1-9d）：批准修改 `ops/seat/container_seat.py`
- **批准**你自己在 `ops/seat/container_seat.py` 中做最小改动：给受信控制容器以**只读**方式挂载同一个网关计量卷，并传入 `--gateway-state`。缺少计量来源时，保守地保留可能已用的份额。这个文件是你在 M1-10a 中写的，本批的目录所有权相应扩展到这个文件。
- 另两项裁定（v0.5.1 的预算维度、v0.5.2 的 abandon 语义）已在 main。
