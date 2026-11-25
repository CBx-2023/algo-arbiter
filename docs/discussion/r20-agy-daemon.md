# R20 · D3 守护进程（`lab/daemon/`）独立复审（M1-10 之前）

- **复审者**：agy（未参与 `lab/daemon/` 实现，将来作为 `host_restricted` / `container` 真实席位接入）
- **复审对象**：`lab/daemon/`（M1-9a、M1-9b、M1-10 准备）、`ops/seat/`、`lab/cli/__main__.py`，对照 `docs/design/d3-agent-integration.md`（v0.4.1）与 `docs/design/d3/`
- **基线提交**：`main@3285211`（干净工作树 + `deps/sapper` 子模块 + 真实 Docker `sapper-lab-solver:v1`）
- **对抗测试套件**：`conformance/review-daemon/test_daemon_adversarial.py`（19 项公开接口测试：11 GREEN、8 RED 最小反例、0 error，不重复 `conformance/claude-probes/daemon/`）

---

## 0. 总结与 M1-10 之前必须修清单

`lab/daemon/` 的安全底座（L0 `append_batch` 原子事件链、对端 UID + 私有组 socket、防符号链接/TOCTOU 工作区快照、跨任务/跨席位隔离、崩溃后重放恢复）设计扎实；但在**以真实被接入 agent 视角端到端跑通**和**对抗边界测试**中，暴露出 **8 项直接阻塞 M1-10 的问题（F1–F8）**。**建议在修复 F1–F8 之后再开启 M1-10 真实 agent 接入。**

### M1-10 之前必须修（单独列出，共 8 项）

| 编号 | 问题摘要 | 代码位置 | 复现证据 | 修复要点 |
|---|---|---|---|---|
| **F1** | `host_restricted` 席位 `0700` 家目录/工作区与非 root 守护进程 `snapshot()` 互斥，`dev.run` 和 `freeze` 必然 `EACCES` | `ops/seat/create_seat_user.sh:142-145`、`lab/daemon/artifacts.py:17,121-127,156-157`、`lab/daemon/tests/uid_check.py:108` | Linux 跨 UID 实测：非 root 操作员对 `0700` / `0710` 目录做 `O_RDONLY\|O_DIRECTORY\|O_NOFOLLOW` 及对 `0600` 文件做 `O_RDONLY` 均报 `PermissionError(13)`；`artifacts.py` 又把 `EACCES` 吞成 `invalid_path` | 明确 `host_restricted` 工作区权限布局（独立于 `0700` HOME，采用 `2750 seat:seat_grp` + 席位 umask `0027` 或受控目录布局），并在 `uid_check.py` 与 `verify_seat_isolation.sh` 补跑跨 UID `freeze`/`dev.run` 验收 |
| **F2** | 审计员无公开动词获知 `task.accept`/`task.reject` 所需的目标 `expected_seq`；且可跳过 `task.ack` 完成读取与验收，留下一条停在 `issued` 却 `closed=true` 的验收卡链 | `lab/daemon/workflow.py:320,341,353,368,379` | **RED**：`test_F2a_unacknowledged_acceptance_card_cannot_read_or_decide`、`test_F2b_auditor_can_discover_target_seq_through_public_verbs` | (a) 在 `deliverable.read` 返回（或验收卡 `target`）中提供 `target_seq`，或以已绑定的交付回执作乐观锁；(b) 禁止 `issued` 态验收卡调 `deliverable.read` / `task.accept` / `task.reject`，按 D3 §5 首个获准动词自动推入 `in_progress` 并在决策时必写验收卡 `delivered` 事件 |
| **F3** | `freeze` / `report.submit` 每段仅一次不可更新，且允许在 `dev.run` 仍为 `queued`/`running` 时冻结，把 `status="running", verdict=null` 永久写死并锁死任务段 | `lab/daemon/development.py:226-257`、`lab/daemon/workflow.py:252-261` | **RED**：`test_F3_freeze_blocks_inflight_run_and_can_update_before_task_done` | (a) 拒绝在同段仍有在途 `dev.run`（至少同 bundle）时 `freeze`；(b) 在 `task.done` 推进为 `delivered` 之前允许以新 `request_key` 生成新冻结回执（`task.done` 绑定最新或显式指定的 `receipt`），仅在 `delivered` 后锁定 |
| **F4** | 卡过期检查位于幂等重放与只读 `dev.result` / `dev.logs` 之前，违反 D3 §8 重放保证，且令截止附近结束的 `dev.run` 结果永久不可读 | `lab/daemon/workflow.py:300-301`、`lab/daemon/development.py:155,159-189` | **RED**：`test_F4a_card_expiry_preserves_idempotent_replay`、`test_F4b_card_expiry_preserves_readonly_dev_result_and_logs` | 先查重放索引（`call_keys` / `development.requests`）再判 `deadline_utc_ms`；对已接纳运行的只读 `dev.result` / `dev.logs`（及已提交写入的重放）放行 |
| **F5** | (a) 无效 `dev.run` 先写 `budget_exhausted` 冻结席位再校验参数/工作区；(b) 已 `delivered` 的任务会被滞后结算的 `dev.run` 反向打成 `budget_exhausted`；(c) 末次成功运行因 Docker 启停开销触及 `wall_seconds` 或多调一次 `dev.run` 会直接冻结席位导致无法 `freeze`/`task.done` | `lab/daemon/development.py:102,105-113,144-148,206-217`、`lab/daemon/dev_engine.py:173-179` | **RED**：`test_F5a_invalid_dev_run_must_not_freeze_seat_on_zero_budget`、`test_F5b_inflight_dev_run_settling_after_task_done_must_not_exhaust_delivered_card` | (a) `snapshot()` 与 `validate_run_options()` 移至 `limits()` 之前；(b) `development.py:102` 移除 `"delivered"`；(c) 在 `task.show` 暴露已用/剩余预算与 `dev_run_id` 列表，并避免"正常跑完最后一次 `dev.run` 却因冻结而无法 `freeze`/`task.done`" |
| **F6** | 隔离 agent 无公开方式列出开发 catalog 内的 `instance` 摘要；且缺少 `lab` CLI 席位动词封装与面向 agent 的协议参数/错误码手册 | `lab/daemon/dev_engine.py:20-49`、`lab/daemon/workflow.py:309-317`、`lab/cli/__main__.py`、`lab/daemon/development.py:17` | 实测 `input.list` 仅返回 catalog 摘要、`input.path` 返回宿主不存在的 `/inputs/dataset/<digest>`；`lab/cli/__main__.py` 无 D3 动词 | 提供受控的 catalog 实例列表接口（或真实只读挂载 `/inputs`）；在 `lab` CLI 接入席位动词并补齐参数、返回与错误码文档；`development.py:17` 报错列出缺失/多余字段 |
| **F7** | 守护进程 `SIGKILL` 重启后，仍在排队（从未启动容器）的 `dev.run` 返回 `interrupted_before_runner_attempt` 且 `usage=null`，却被按满额预留扣除 `cpu_seconds`/`wall_seconds`（及 `dev_runs`） | `lab/daemon/development.py:94-99`、`lab/daemon/dev_engine.py:131-141` | **RED**：`test_F7_sigkill_while_dev_runs_queued_must_not_charge_unlaunched_runs`（2 个排队作业各被扣 `cpu=5, wall=10`） | 对 `interrupted_before_runner_attempt`（Runner 无 attempt 计划、未创建容器）将 CPU/wall 计费置 0，且明确不因此误触 `budget_exhausted` |
| **F8** | 席位令牌硬编码 15 分钟上限且无不换代续期路径，长任务运行至 15 分钟时必然突发性 `unauthorized` | `lab/daemon/registry.py:148,164` | 代码核验：`expires_utc_ms = min(expires_utc_ms, issued + 15 * 60 * 1000)`；续期强制 `generation += 1` + 新 `approval` ID | 在 M1-10 启动前明确令牌续期机制（批准有效期内同代刷新或可配置 TTL，并在运维文档写明运行期换凭据流程） |

---

## 1. 作为未来被接入 agent 的实操走查

以"未看过服务端源码、只读 `docs/design/d3-agent-integration.md`、`docs/reports/M1-9a.md`、`docs/reports/M1-9b.md`、`docs/ops/m1-10-prereqs.md` 并调用 `python -B -m lab.daemon.client`"的视角，端到端走查完整工作流：

### 1.1 能否只靠文档和测试客户端走完"领卡 → dev.run → dev.result → freeze → done"？

实测通过真实 `client.py` 子进程跑通了 `task.list → task.show → task.ack → input.list → input.path → dev.run → dev.result → dev.logs → freeze → task.done`（见 `test_client_cli_full_lifecycle_and_default_bga_anytime_trap`，GREEN），但**仅靠文档与公开接口无法独立完成**，存在 4 处硬断链：

1. **找不到 `dev.run` 的合法 `instance` 摘要（F6）**：`task.show` 与 `input.list` 只给出 `{"kind": "dataset", "digest": "<catalog_sha256>"}`。`input.path` 返回 `/inputs/dataset/<catalog_sha256>`，但在 M1-9a/9b 阶段该路径尚未挂载（`M1-9a.md:28`），且 `prohibitions` 禁止读取仓库 `packages/`。`dev_engine.py` 既不接受 `"tiny-v1.1"` 这样的名称，也没有列出 catalog 内实例摘要的动词——若任务卡 `goal` 里未手工贴出 64 位实例摘要，隔离 agent 根本调不通第一次 `dev.run`。
2. **审计员拿不到 `task.accept` 的 `expected_seq`（F2）**：`task.show(work)` 对审计员返回 `denied`，`task.show(review)` 和 `deliverable.read` 返回的 12 个键中均不含目标工作卡的 `seq`。一旦工作卡经过 `task.block`/`task.unblock` 或重派（`seq != 4`），真实审计员只能盲猜整数。
3. **缺少 `lab` 席位命令行与协议参考（F6）**：D3 §5 与 §7 约定 agent 通过 `command(lab)` 调动词，但 `lab/cli/__main__.py` 目前只有 M0 命令；测试客户端 `lab/daemon/client.py` 要求每次把参数写成临时 JSON 文件传 `--params-file`，且文档未给出各动词完整的字段类型、返回结构与错误码表（例如 `dev.run` 隐式把 `acknowledged` 推进为 `in_progress`，后续 `task.done` 必须猜到 `expected_seq` 已经从 `2` 变成了 `3`）。
4. **`host_restricted` 真实建户后 `dev.run`/`freeze` 必然失败（F1）**：`ops/seat/create_seat_user.sh:142` 创建的 `/Users/<seat>` 为 `0700`，而 `artifacts.py:124` 以非 root 操作员身份逐层 `O_RDONLY | O_DIRECTORY | O_NOFOLLOW` 打开工作区路径。我们在无网络 `sapper-lab-solver:v1` 容器内用 `uid=21000`（已加入 `labseat1_grp=22001`）实测访问 `uid=21001, gid=22001` 的目录与文件：
   - `/tmp/seat_home`（`0700`）：`O_RDONLY|O_DIRECTORY|O_NOFOLLOW` → **`PermissionError(13, Permission denied)`**；
   - `/tmp/seat_home`（`0710`，仅组穿越）：`O_RDONLY|O_DIRECTORY|O_NOFOLLOW` → **`PermissionError(13, Permission denied)`**；
   - `/tmp/seat_home/work/s.py`（`0600`）：`O_RDONLY|O_NOFOLLOW|O_NONBLOCK` → **`PermissionError(13, Permission denied)`**；
   - 仅当父目录 `0750` 且文件 `0640` 时才成功。但把整个 `$HOME` 设为 `0750` 会扩大 OAuth 配置目录的可见面，因此工作区目录布局必须在 M1-10 前定型。

### 1.2 错误信息能否让 agent 知道下一步怎么做？

| 错误场景 | 实际返回 | 可行动性评估 |
|---|---|---|
| `dev.run` 缺参/多参（`development.py:17`） | `invalid_request: missing or unexpected development parameter` | **差**：不说明缺了哪个字段或哪个字段多余（对比 `workflow.py:25` 会列出 `expected fields: ...`） |
| 跨 UID 读工作区 `EACCES`（`artifacts.py:157`） | `invalid_path: cannot snapshot the registered workspace selection` | **误导**：把权限不足伪装成路径无效，agent 会反复改 `path` 却找不到真因 |
| `expected_seq` 过期（`workflow.py:354`） | `stale: expected sequence no longer current` | **中**：工作席位可调 `task.show` 恢复，但审计员无权 `task.show(work)`，彻底卡死 |
| 同段二次 `freeze`（`workflow.py:258`） | `conflict: a different receipt exists for this task segment` | **差**：未告知该段已不可更改、也无重试/覆盖途径 |
| 令牌过期 / 换代 / 撤回（`registry.py:202`） | `unauthorized: invalid or expired seat credential` | **可接受（安全考量）**：但配合 15 分钟硬上限，agent 需在文档中获知如何请求刷新凭据 |
| 预算在途占满（`development.py:146`） | `budget_reserved: in-flight runs hold the remaining budget` | **好**：清晰表明软拒绝，可等待在途运行结算后重试 |

### 1.3 会让 agent 卡住、误操作或重复扣费的陷阱

1. **默认 `anytime` 求解器撞上强制 `oneshot`（静默扣费）**：`dev_engine.py:58` 写死 `protocol.mode = "oneshot"`，而仓库内 `solvers/bga` 与 `solvers/baselines/*` 默认均为 `anytime`。实测 `entry=["python3", "-B", "-m", "solvers.bga"]` 运行正常退出 0，却因为写出到 `/output/candidates/` 而被裁判判 `no_submission`、`objective: null`，白白扣掉 1 次 `dev_runs` 与时间预算。
2. **在途 `freeze` / 修改后二次 `freeze` 永久锁死任务段（F3）**：在 `dev.run` 尚未结束时调 `freeze`，daemon 直接成功并把 `"status": "running", "verdict": null` 写进 `task-deliveries`；随后任何修改或等待完成后的再次 `freeze` 均报 `conflict`，整段卡彻底作废。
3. **工作区多一个非隐藏文件导致 `freeze` 静默丢失全部实验证据**：`development.py:248` 严格按 `job["bundle"] == bundle` 匹配历史运行。若 agent 跑完 `dev.run` 后在工作区写了一个 `notes.md` 或临时脚本再 `freeze`，bundle 摘要变化，`freeze_checks()` 静默产出 `runs: []` 且无任何告警，同时把空证据永久锁死在 `task-deliveries`。
4. **看不见剩余预算 + 末次运行/误触多一次即冻结席位（F5）**：`task.show` 不返回已用 `dev_runs`/`cpu_seconds`/`wall_seconds`，也不返回本卡已提交的 `dev_run_id` 列表。agent 一旦记错次数多发一次 `dev.run`，或最后一次**有效**运行因 `dev_engine.py:179` 将 Docker 启动/关停耗时计入 `wall_seconds` 而触顶，席位立刻进入 `budget_exhausted` 冻结，连已经做完的 `freeze` 和 `task.done` 都无法提交。
5. **`python3 -u` 与 `python3 ./script.py` 被 `invalid_entry` 拒绝（S1）**：`dev_engine.py:95-107` 仅允许 `("-B", "-I", "-S")` 与 `/solver/`、`/work/` 前缀，常见的 `["python3", "-u", "solve.py"]` 和 `["python3", "./solve.py"]` 均被拒（而直接执行分支允许 `./`），且拒绝前 `snapshot()` 已把工作区写入 CAS（`development.py:213`）。
6. **`client.py` 15 秒固定超时 + 全局串行锁（S2）**：`server.py:205` 在 `async with self.serial:` 内同步遍历/哈希最大 8 MiB 工作区或 base64 编码最大 ~10.7 MiB 的 `deliverable.read`，若某席位或操作员在 15 秒超时后重试：相同 `request_key` 还好，若换了新 `request_key` 则会重复扣费。
7. **守护进程 `SIGKILL` 导致排队中未启动的 `dev.run` 被满额扣费（F7）**：同次重启中，4 个已入 Docker 的运行按真实 cgroup 计量结算（~0.09s CPU / ~3.5s wall），但 2 个从未启动容器的排队作业却被扣了满额预留（各 `cpu=5, wall=10`）。

---

## 2. D3 v0.4.1 正文与 `lab/daemon/` 逐节对照

### 2.1 逐节一致性核对表

| D3 章节 | 规范核心要求 | `lab/daemon/` 实现状态 | 一致性判定与差异说明 |
|---|---|---|---|
| **§3 身份与鉴权** | 每席位独立 Unix socket；短期不透明令牌绑定 `seat_id + generation`；过期/吊销/换代立即生效；核对端点/令牌/`seat_id`/`generation`/`task_id` 五者一致；审计不记令牌明文 | `registry.py`、`server.py` | **基本一致，有偏离**：五元组核验与 L0 零明文令牌均通过实测；但 ① `registry.py:164` 硬编码 15 分钟上限且无同代续期（F8）；② 审批主体硬编码 `"Claude，依 D-006"`（S5）；③ 宿主受信角色仍共享 `--test-same-uid` 测试路径，真实多 UID 尚待 M1-10 落地 |
| **§4 授权** | 动词 ∈ `VERBS[role] ∩ 席位 ∩ 卡`；对象归属；`revision` 当前且未过期；席位级动词无需卡；验收卡绑定 `target`，交付者不能自验，新 revision/attempt 使旧验收卡失效 | `policy.py`、`workflow.py` | **核心一致，有缺陷**：`authorize` 与 `make_d3.py` 一致，重派（含同 revision 升 attempt）立即令旧验收卡失效；但 ① `expired` 检查挡在重放与只读 `dev.result`/`dev.logs` 之前（F4）；② 未 `task.ack` 的 `issued` 卡可调 `input.list`/`input.path`/`deliverable.read`/`task.accept`/`task.reject`（F2/S5） |
| **§5 动词表** | 28 个动词（4 个席位级 + 24 个卡级）；经 `lab` 命令行调用；`task.start` 规定"同一 revision 的第一个获准执行的动词也视作开始"；`task.done` 只作通知由服务写 `delivered` | `workflow.py`、`development.py`、`lab/cli/__main__.py` | **部分实现，有偏离**：已实现 17 个动词（`task.list/show/ack/start/block/unblock/done`、`input.list/path`、`dev.run/result/logs`、`freeze`、`report.submit`、`deliverable.read`、`task.accept/reject`）；其余 11 个返回 `not_implemented`（多属 M2）。偏离点：① `lab` CLI 未接入席位动词（F6）；② 仅 `dev.run`/`freeze`/`report.submit` 自动推进 `acknowledged -> in_progress`，`input.*`/`deliverable.read`/`task.accept`/`task.reject` 未自动推进；③ 无 `task.abandon` 动词（F9） |
| **§6 卡与预算** | 宿主硬预算 `dev_runs` / `cpu_seconds` / `wall_seconds` / `max_turns` / `deadline_utc_ms`；"席位预算是总额，任务预算从中预留，任务结束时释放未用部分"；`machine_checks` 与 `human_criteria`；`prohibitions` 须有落实点 | `policy.py`、`workflow.py`、`development.py`、`dev_engine.py` | **多处未落实/偏离**：① `max_turns` 完全未计量/未执行（F10）；② `card.issue` 不向席位总额预留也不检查多卡之和超卖，`available()` 永久累计历史 `dev-admissions` 而非"任务结束释放未用预留"（F10）；③ `machine_checks` 仅原样抄入 `checks.criteria`，未在 `freeze`/`task.done`/`task.accept` 做谓词校核（S3）；④ `prohibitions` 为纯文本无落实映射；⑤ `tokens` 硬预算校验了适配器属性，实际网关计量待 M1-10/M2 |
| **§8 事件链** | 从 `seq 1, null -> issued` 起可独立重放；`blocked` 记录 `resume_to`；同 attempt `blocked -> issued` 为解除阻塞，升 `attempt` 为重派；按 `(task, rev, att, actor.id, request_key)` 幂等重放不追加；`append_batch` 同写 `task-events`/`task-requests`/`task-outbox`；`abandoned` 终态；分页后缀带前序锚点 | `policy.py`、`workflow.py`、`development.py` | **核心扎实，有 4 处偏离**：① 过期后重放已提交请求报 `expired` 破坏幂等保证（F4）；② 已 `delivered` 任务可被滞后 `dev.run` 结算追加 `delivered -> budget_exhausted`（F5）；③ 未 `ack` 的验收卡决策后不写自身 `delivered` 事件（F2）；④ 无触发 `abandoned` 终态的动词（F9），`task-outbox` 消费者待 M2 接入，`task.show` 尚无分页参数（但改派时已提供 `previous_event` 锚点） |

### 2.2 规范写了而实现没做 / 偏离的项

| 类别 | 项目 | 说明 | 归类 |
|---|---|---|---|
| 未实现（计划延后至 M2） | 11 个管理/研究循环动词 | `approval.request`、`board`、`hypothesis.new`、`dispatch.variants`、`package.propose`、`package.review`、`prereg.draft`、`prereg.submit`、`prereg.review`、`compare.sign`、`report.render`（均在权限校验后返回 `not_implemented`） | 正常阶段边界 |
| 未实现（计划延后） | `task-outbox` 到 sapper 的投影消费者、`/inputs/<kind>/<digest>` 真实挂载、网关 token 计量 | 见 `M1-9a.md:28`；其中 `/inputs` 缺失叠加无 catalog 查询动词已阻塞 M1-10（见 F6） | `/inputs` 属 F6；其余待后续 |
| 未实现（规范要求） | `lab` CLI 席位动词入口（§5 / §7 `command(lab)`） | 仅有测试模块 `lab.daemon.client` | **F6（M1-10 前）** |
| 未实现（规范要求） | `abandoned` 终态入口（§8） | `TRANSITIONS` 允许，但无任何席位或运维动词可触发，导致失效验收卡永久僵尸化 | **F9（必须改）** |
| 未实现（规范要求） | `max_turns` 宿主硬预算与 `card.issue` 席位预算预留/释放（§6） | schema 校验了字段，服务端不预留、不限额、不计量 `max_turns` | **F10（必须改）** |
| 未实现（规范要求） | `acceptance.machine_checks` 谓词求值（§6） | `freeze_checks()` 仅抄录 `criteria`，空 `runs: []` 也可 `task.accept` | **S3（建议改）** |
| 偏离规范 | 过期拦截在重放之前（§8）、`delivered` 被滞后结算打成 `budget_exhausted`、未 `ack` 验收卡可读可决断且缺 `delivered`、读动词不触发自动 `in_progress` | 见 F2、F4、F5、S5 | **F2/F4/F5（M1-10 前）、S5** |

### 2.3 实现了而规范没写的项

| 项目 | 代码位置 | 说明与评估 |
|---|---|---|
| 运维端点 `admin.sock` 及 6 个运维动词 | `server.py:98,167-186`、`workflow.py:156-167` | `seat.register`、`seat.revoke`、`card.issue`、`delivery.record`、`events.validate`、`adapter.validate`；必要的管理面设计，建议补录进 D3 运维附录 |
| 方案 (b) `socket_gid` + `0660 operator:seat_gid` + `0711` 目录模型 | `registry.py:83-138`、`server.py:101-106,294`、`ops/seat/` | 解决 macOS 非 root 守护进程 `chown` 限制，安全校验严密（禁 `staff`/共享组/他席组交叉），但必须与 `host_restricted` 工作区权限协同修复（F1） |
| 15 分钟令牌绝对上限 | `registry.py:164` | D3 §3 只说"短期"，未定 15 分钟天花板；无平滑续期会卡死 M1-10 长任务（F8） |
| 硬编码审批主体 `"Claude，依 D-006"` | `registry.py:157` | D3 §10 要求如实记录批准主体，不应在代码写死个人/单一主体（S5） |
| `budget_reserved` 软错误码 | `development.py:146` | 区分"在途运行暂时占满时间预算"与"永久耗尽"，非常有价值，建议写入 D3 规范 |
| `dev.run` 固定执行轮廓与硬编码 `GEN_CATALOG` | `dev_engine.py:16-17,58-64`、`artifacts.py:15-16` | `oneshot`、256 MiB、1 线程、150 ms 关闭容差、16 KiB 日志上限、`8 MiB / 2048` 条目打包上限、4 并发信号量、硬编码 `GEN_CATALOG` 摘要；建议文档化并放宽 `oneshot` 限制（S6） |
| `task.show` 改派隐私隔离与 `previous_event` 锚点 | `workflow.py:148-152` | 任务改派给新席位后自动截断前任事件并附前序摘要，设计优秀（K4） |
| `client.py` 1 MiB `MAX_FRAME` 与 15 秒客户端超时 | `client.py:8,19`、`server.py:198-199` | 入站 1 MiB 上限与出站无上限不对称（8 MiB 冻结经 `deliverable.read` 返回 ~10.7 MiB 单行 JSON） |

---

## 3. 公开接口对抗测试结果（`conformance/review-daemon/`）

测试套件严格遵循 `conformance/review-wp9/` 与 `conformance/review-m0/` 约定：仅调用公开的 `lab.daemon.server`、`lab.daemon.client`、真实 AF_UNIX socket 与真实 Docker `sapper-lab-solver:v1`；不重复 `conformance/claude-probes/daemon/`（畸形帧、60 并发 `task.list`、越权 socket 动词、目录/根目录符号链接）或 `lab/daemon/tests/` 已有断言。**GREEN** 表示当前防护成立；**RED** 表示可稳定复现的未修复 M1-10 阻塞缺陷。

实测命令（在合并 `main@3285211` 后的工作树上执行）：

```sh
<venv>/bin/python -B -m unittest discover -s conformance/review-daemon -p 'test_*.py' -v
```

总计运行 **19 项测试，用时 47.531 秒：11 GREEN、8 RED、0 error**。

| 分类 | 测试用例 | 结果 | 关键观测 / 反例证据 |
|---|---|---|---|
| **A. Agent 可用性** | `test_client_cli_full_lifecycle_and_default_bga_anytime_trap` | **GREEN** | `client.py` CLI 走通全链（`valid`, obj=10）；复现不带 `--mode oneshot` 的 BGA 静默得 `no_submission` |
| **A. Agent 可用性** | `test_F2a_unacknowledged_acceptance_card_cannot_read_or_decide` | **RED (F2)** | 未 `task.ack` 的 `issued` 验收卡直接调 `deliverable.read` 返回 `ok: true`，可绕过领取 |
| **A. Agent 可用性** | `test_F2b_auditor_can_discover_target_seq_through_public_verbs` | **RED (F2)** | `task.show(work)` 被拒，`deliverable.read` 与 `task.show(review)` 均无 `target_seq`，审计员无法获知 `seq=6` |
| **A. Agent 可用性** | `test_F3_freeze_blocks_inflight_run_and_can_update_before_task_done` | **RED (F3)** | 在途 `dev.run` 期间 `freeze` 返回 `ok: true`；修改工作区后在 `task.done` 前再 `freeze` 报 `conflict` 永久锁死 |
| **A. Agent 可用性** | `test_F5a_invalid_dev_run_must_not_freeze_seat_on_zero_budget` | **RED (F5)** | `dev_runs=0` 时发送非法 `entry`/`seed`，返回 `budget_exhausted` 并把任务与席位直接冻结 |
| **B. 资源耗尽** | `test_queued_dev_runs_beyond_concurrency_limit_and_budget_reserved` | **GREEN** | 6 并发 `dev.run` 呈 4 `running` + 2 `queued`；第 7 个返软错误 `budget_reserved`（不冻结）；结算释放后第 7 个成功 |
| **B. 资源耗尽** | `test_oversized_utf8_binary_and_symlink_logs_on_gen_dev_catalog` | **GREEN** | 在 `GeneratorSpec v1 dev` catalog 上：`/output/progress.jsonl -> /etc/passwd` 返回空串不泄密；含 `\xff\x00` 与跨 16 KiB 边界中文日志安全截断（`<= 16384` B，`truncated=true`） |
| **B. 资源耗尽** | `test_large_report_boundary_and_large_freeze_readback` | **GREEN** | `>1 MiB` 报告被客户端 `MAX_FRAME` 拒；950 KiB 报告成功读写闭环；1.2 MiB 冻结工作区经 `deliverable.read` 完整读回（出站 JSON 约 1.64 MiB） |
| **B. 资源耗尽** | `test_workspace_entry_and_byte_limits_over_socket` | **GREEN** | 经公开 `freeze` socket：`8 MiB + 1 B` 与 `2050` 文件均干净返回 `bundle_limit`，不写 `task-deliveries`、不伤守护进程 |
| **C. 时序与竞态** | `test_F4a_card_expiry_preserves_idempotent_replay` | **RED (F4)** | 过期后重放已提交的 `task.ack` 返回 `expired` 而非原回执（违反 D3 §8） |
| **C. 时序与竞态** | `test_F4b_card_expiry_preserves_readonly_dev_result_and_logs` | **RED (F4)** | 过期前接纳的 `dev.run` 在过期后调只读 `dev.result`/`dev.logs` 返回 `expired` |
| **C. 时序与竞态** | `test_F5b_inflight_dev_run_settling_after_task_done_must_not_exhaust_delivered_card` | **RED (F5)** | 已 `delivered` 的任务在后台 `dev.run` 结算后被追加 `(5, 'delivered', 'budget_exhausted')` |
| **C. 时序与竞态** | `test_seat_generation_rotation_midflight_revokes_old_and_preserves_inflight_run` | **GREEN** | `dev.run` 运行中换代 `gen=2`：`gen=1` 令牌与错配世代即刻 `unauthorized`；`gen=2` 重放 `dev.run` 不重复扣费并完成 `dev.result → freeze → done` |
| **C. 时序与竞态** | `test_reissue_target_immediately_invalidates_review_before_and_after_new_delivery` | **GREEN** | 验收卡签发后将工作卡同 revision 重派为 `attempt=2`，重交付前后旧验收卡的 `deliverable.read`/`accept`/`reject` 均立刻 `denied` |
| **C. 时序与竞态** | `test_competing_acceptance_cards_commit_once_and_reassignment_hides_prior_reason` | **GREEN** | 双审计员持不同验收卡并发 `task.accept` 仅 1 份落账；任务改派新席位后前任 `block` 原因不泄露且附 `previous_event` |
| **D. 跨任务访问** | `test_cross_task_same_seat_inputs_freeze_runs_request_keys_and_reissue_runs` | **GREEN** | 同席位双卡互不可越权调 `input.path`/`dev.run`；共用工作区下卡 B `freeze` 不泄露卡 A 的运行证据（`runs=[]`）；同名 `request_key` 跨任务不冲突；同卡升 `attempt=2` 不可读 `attempt=1` 的 `dev_run_id` |
| **D. 跨任务访问** | `test_cross_task_acceptance_checks_swap_is_denied` | **GREEN** | 同一审计员持两张验收卡，将卡 2 的 `checks` 摘要张冠李戴提交给卡 1 被 `denied` |
| **E. 重启与重放** | `test_sigkill_replay_across_freeze_report_done_and_accept` | **GREEN** | `freeze`（含冻后改写工作区）、`report.submit`、`task.done`、`task.accept` 跨 `SIGKILL` 重放均返回完全一致回执，6 条 L0 流零新增记录，同键异参均返 `conflict` |
| **E. 重启与重放** | `test_F7_sigkill_while_dev_runs_queued_must_not_charge_unlaunched_runs` | **RED (F7)** | 6 并发中 2 个排队未启动容器的作业在 `SIGKILL` 恢复后呈 `interrupted_before_runner_attempt`，却仍各扣 `cpu_seconds=5, wall_seconds=10` |

另附 **F1 跨 UID 权限独立实证**（`sapper-lab-solver:v1` 无网容器，`fixtureop(21000)` 已入 `labseat1_grp(22001)`，访问 `labseat1(21001:22001)`）：
`home 0700` → `PermissionError(13)`；`home 0710` → `PermissionError(13)`；`file 0600` → `PermissionError(13)`；仅 `home 0750` + `file 0640` 通过。

---

## 4. 三档结论汇总

### 第一档：必须改

- **M1-10 之前必须修（8 项）**：**F1**（`host_restricted` 工作区 `0700` 权限与 `snapshot()` 互斥）、**F2**（审计员缺 `target_seq` + 跳过 `ack` 验收）、**F3**（`freeze` 锁死在途运行且 `task.done` 前不可重冻）、**F4**（过期拦截在重放与只读 `dev.result`/`dev.logs` 之前）、**F5**（无效 `dev.run` 先冻结席位 + 滞后结算打翻已 `delivered` 任务 + 预算耗尽锁死交付）、**F6**（缺 catalog 实例发现与 `lab` 席位 CLI/协议文档）、**F7**（`SIGKILL` 排队未启动作业满额扣费）、**F8**（15 分钟硬上限令牌无平滑续期）。
- **M1-10 之后 / M2 之前必须修（2 项）**：
  - **F9**：补齐 `abandoned` 终态动词，使因目标重派或竞争验收而永久失效的验收卡能够体面关闭，不再作为 `closed: false` 僵尸任务滞留 `task.list`。
  - **F10**：按 D3 §6 落实 `card.issue` 席位预算预留/释放机制，并在协议适配层落地 `max_turns` 硬预算计量与执行。

### 第二档：建议改

- **S1（入口校验过窄）**：`dev_engine.py:95-107` 放行 `python3 -u` 与 `python3 ./script.py`，减少真实 agent 踩坑。
- **S2（全局锁阻塞与帧大小不对称）**：将 `snapshot()` 与 `deliverable.read` 的磁盘 I/O / base64 编码移出 `server.serial` 事件循环锁（或放入线程执行）；明确 `report.submit` 语义大小上限，并考虑对大 `deliverable.read` 增加流式/分页或可调客户端超时。
- **S3（`machine_checks` 机检与静默空证据告警）**：在 `freeze` / `task.done` / `task.accept` 中逐步落实 `all_required_verdicts_valid`、`objective_at_most` 等谓词校验；当卡有 `dev.run` 历史但本次 `freeze` 因工作区变动导致 `runs == []` 时，在回执中显式提醒。
- **S4（键空间隔离与失败结构统一）**：`workflow.py:366,393` 避免 `task.done` 直接把席位 `request_key` 拼入 `lab-daemon` 命名空间（实测传 `"issue/1/1"` 会误撞 `seq 1` 报 `request key reused`）；统一 `development.py:80-82` 与 `dev_engine.py:137-140` 的失败字段名（`reason` 与完整 `logs` 结构）。
- **S5（细节一致性）**：去除 `registry.py:157` 硬编码的审批主体；让 `input.list`/`input.path` 遵循 D3 §5 要求（需 `acknowledged` 并视首个获准动词为开始）；避免无效 `dev.run` 提前写 CAS；对被截断的 `cpu_seconds`/`wall_seconds` 在 `dev.run` 回执中返回实际生效上限。
- **S6（开发协议扩展）**：为 M1-10 之后的算法迭代预留受控的 `anytime`（及合理内存上限）选项，避免 `dev.run` 仅支持 `oneshot` 而与论文/M1-6 基线协议脱节。

### 第三档：可以保留

- **K1**：L0 `append_batch` 原子事件链 + 启动全量完整性重放 + `SIGKILL` 跨重启幂等重放（已验证 `freeze`/`report.submit`/`task.done`/`task.accept` 及在途容器恢复均零重复）。
- **K2**：基于 `SO_PEERCRED`/`getpeereid` + 每席位私有组 `0660` socket + `0711` 不可列举目录 + 零明文令牌存储 + 世代号单调递增的席位身份模型。
- **K3**：工作区 `O_NOFOLLOW` 双遍 TOCTOU 快照、硬链接/符号链接/特殊文件拦截、`8 MiB / 2048` 上限封顶，以及 `progress.jsonl` 经 WP2 快照防符号链接泄密与 16 KiB 有界截断。
- **K4**：跨任务/跨席位对象隔离、同 revision 重派即刻废止旧验收卡、双验收卡并发仅一胜、改派隐藏前任原因并附 `previous_event` 锚点，以及异常 fail-closed 停服保护。
- **K5**：4 并发信号量限流 + `budget_reserved` 软拒绝（不冻结席位）与结算自动释放未用预留时间。
