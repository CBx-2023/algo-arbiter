# R15 · D3 v0.2 复审与本机 Codex 协议核验

**R11 的四项中，席位鉴权和就绪判断已在设计层解决；授权闭环和任务事件仍是部分解决。** 可以据此制作 M1 双席位原型。冻结接口前，先让一个算法席位交付、一个不同身份的验收者合法验收，并证明这条链在重派和重放后仍然唯一。Codex 示例的协议参数已在 macOS 本机核实，替换建议见下文。本轮审查基线为 `19789ba`。

| R11 必须改项 | 裁定 | v0.2 的证据与剩余缺口 |
|---|---|---|
| 1. 动词授权落到席位、任务、对象、阶段 | **部分解决** | §4–6 写明交集、对象归属、阶段投影和交付回执，卡增加 seat_id/revision/attempt，角色外动词已被 schema 拒绝。seat@2 却没有字段或必需引用表达“本席允许的动词”；外部验收者如何读目标卡、从哪份授权取得 accept/reject 也未闭环。 |
| 2. 宿主验证席位身份 | **已解决（规范层）** | §2–3、§11 明确独立端点、凭据与世代绑定、服务端吊销、按受信登记判断，并规定同角色两席的交叉反测。M1 仍需实测真实 OS 身份、socket 权限和旧凭据拒收。目录权限对同一 UID 的不同进程不能提供这项隔离。 |
| 3. 就绪、投递与确认 | **已解决（规范层）** | §7、§9 给出 ready/busy/unknown、世代、时间与证据；unknown 不投递，普通 TUI 走收件箱，领取必须有 ack。Codex 单次进程有可观测的成功和失败边界；下轮由 launcher 创建新进程。 |
| 4. 状态转移与权威账本 | **部分解决** | §8 明确旧态、前置检查、唯一 seq、幂等请求、事件和 outbox 原子写。但示例校验接受无起点链、跳过 ack 和重用 request_key 的历史；revision/attempt 换代与 WP1 索引规则还需落到可重放的记录。 |

## 必须改

**1. 给“受派人工作”和“另一人验收”各一条可执行的授权路径。** 示例算法卡不能含 `task.accept`，因为它必须是 algorithm 角色动词的子集。另一方面，§3–5 要求请求者与任务归属相符，`task.show/list` 也只读本席位的卡。把原卡交给 auditor 并不能自然满足这两条约束；给算法席位增加 accept 又会破坏职责分离。

最小改法：席位登记显式持有 `allowed_verbs` 或不可变、可解析的 grant 引用。业务实现可二选一：签发独立的验收卡，输入绑定目标卡的 task_id、revision、attempt 与交付回执摘要；或为签发者/审计者签发仅限该交付的读取和验收授权。服务检查验收人与交付人不同，检查对象与版本一致。首次签发、创建席位申请及 task.list 这类无现成目标卡的动作也应写清授权来源。每个 enabled deliverable 都要有产生回执的动词，例如 writer 的 `report.render` 是否产出表中 `report` 验收所需的回执。**验收一个正常例和两个反例：** 指定审计者能验这份交付；另一审计席位不能仅凭角色读取它；交付者不能自验。依据：D3 §3–5、§8，`d3/verbs.json`、`seat-v2.schema.json`、`task-card-example.json`。

**2. 让事件从第一条就可独立重放。** 我在临时副本中用原生成器的 event schema 与 `events_errors` 检查了以下历史，三者都通过（空错误列表）：

| 输入 | 需要服务落实的决定 |
|---|---|
| 第一条就是 seq=9、delivered → accepted，没有 issued 和交付回执 | 完整任务流以 seq=1、null → issued 开始。分页后缀另须有可信前序锚点。accept/reject 核对审核身份、证据摘要和前态。 |
| issued → blocked → in_progress，从未 acknowledged | 保留阻塞前状态，unblock 返回原态；或明确要求未领取的卡先完成 ack。不能仅因解除阻塞而取得执行权。 |
| acknowledged → in_progress 重用上一条 ack 的 request_key | 重放依据服务端的请求索引（任务/版本/调用主体 + request_key、参数摘要和原回执）。将索引、下一 seq 的事件、outbox 放在同一 `append_batch` 中；同键异参或旧前态拒绝。仅以 task_id/seq 为键不足以识别换了 seq 的旧请求。 |

明确新 revision 的起点、seq 是否跨 revision 连续、attempt 何时递增、旧领取何时失效；在事件中绑定卡摘要或能唯一解析的 revision/attempt。当前 `events_errors` 要求相邻记录 revision 相同，与“以新 revision 恢复”还没有连接规则。以上实测是**设计自检的覆盖缺口**；此阶段未运行真实授权守护进程，不能把 schema 接受等同于生产服务已执行。依据：D3 §6、§8；`make_d3.py` 的 TRANSITIONS、cross_errors 和 events_errors。

## 建议改

**将 adapter-codex 的 TO VERIFY 换成本机限定的协议记录。** 可执行文件为 `/opt/homebrew/bin/codex`，版本输出 `codex-cli 0.171.0`，平台 Darwin arm64。实测使用真实 CLI、临时空工作目录、独立 HOME/CODEX_HOME/XDG_CONFIG_HOME、非 TTY、stdin 输入；推理端为仅监听 127.0.0.1 的合成 Responses 服务。没有复制个人凭据，没有调用真实付费模型，也没有创建 OS 用户或 Linux 席位。这一设置能同时观察 CLI 输出和它实际向网关请求的模型名。

以下是实际可用的 **argv 顺序**（占位路径由 launcher 填充，每个参数独立传入）：

```text
/opt/homebrew/bin/codex --no-daemon -a never exec --strict-config --json
    --ephemeral --ignore-rules --skip-git-repo-check
    --sandbox read-only --model gpt-6.2-astra -C <seat-workdir> -
```

- `-a never` 是**顶层**选项，必须在 `exec` 前；反向写成 `codex exec -a never`，本机直接报 `unexpected argument '-a' found`。适配器最好保存一份完整 argv 模板，避免机械地把 unattended.flags 追加到子命令后。尾端 `-` 从 stdin 读一次 prompt；传完即关闭 stdin。
- 成功路径：网关观察到一次 `POST /v1/responses`，请求的 model 为 `gpt-6.2-astra`。stdout 的顺序为 `thread.started → turn.started → item.completed(agent_message: R15_OK) → turn.completed(usage)`，stderr 为空，进程退出 **0**。将 `read-only` 换成 `workspace-write` 重跑同一无工具任务，也得到成功终结事件及退出 0。该测试验证两种参数可用，没有测文件系统逃逸或写权限边界。
- 失败路径：同一网关返回合成 HTTP 403，stdout 为 `thread.started → turn.started → error → turn.failed`，退出 **1**。只在**本次进程**的 JSONL 收齐成功终结事件且退出 0 后，释放 launcher 的在途槽位。失败/突然 EOF/非零退出单独记账；证据不完整时为 unknown 并对账。stdout 的一行文本、某个 item 完成或 usage 都不能代替终结事件，更不能生成 task.accept。建议 evidence 绑定子进程、thread_id、seat_generation 与任务版本。
- 测试配置显式选用了隔离 CODEX_HOME 下的 `model_provider="d3fixture"`；该 provider 的 `wire_api="responses"`、base_url 为临时回环地址、env_key 为仅含测试值的 `D3_PROBE_KEY`，并关闭 WebSocket、请求及流重试以使两条路径可复验。还使用 `web_search="disabled"`、`[features] apps=false, hooks=false, multi_agent_v2=false`、`[agents] enabled=false`，未配置 MCP。合成请求没有工具执行。不要把 `--ignore-user-config` 再叠到这个方案上，否则预期的 seat provider 配置也被忽略；`--ignore-rules` 适用于本次空目录探针，依赖 execpolicy 规则的正式席位应保留并锁定自己的受信规则。
- `--ephemeral` 只承诺不保存会话文件：本轮工作区始终为空，临时 CODEX_HOME 里仍出现日志/状态 SQLite、installation_id、临时目录等。应按席位分别配置和清理。审批 never 表示不会等待人工批准，sandbox 约束的是模型发起的命令；CLI 进程读取范围、凭据与网络出口仍按 §2、§11 用专用 OS 身份或容器验收。API key、网关硬 token 计量、Linux arm64 可执行性需在目标席位验；本轮验证了本机协议与自定义网关路由，合成 usage 不能作计费证明。[Codex 官方非交互模式说明](https://developers.openai.com/codex/noninteractive)

**把跨文件和角色测试补到 M1 第一张卡。** 在临时目录重建 D3，7 个正例文件、8 个结构负例、2 个跨文件负例和 1 个事件负例均按预期通过，退出 0；生成 JSON 与提交版本逐字节一致。新增检查应验证 card.seat_id/role 与受信席位匹配，卡级 token.hard 同样受 adapter.metering 限制，以及 checker 的 threshold 类型与 predicate 对应。现有单卡 schema 会接受 `objective_at_most: true` 这种阈值组合。§11 的成功清单宜按角色列出；scout 不应被要求成功运行 dev.run。host 席位中不同模型若共用同一 OS UID，不宜仅凭专属目录认定已经隔权。

## 可以保留

保留 v0.2 的独立席位端点与短期令牌、生成号撤销、协议优先和 TUI 的 unknown 不投递、用户批准绑定对象摘要、受信账本 → outbox → 图的单向投影。下一次验收用两个同角色工作席位和一个独立验收席位，即可同时覆盖成功交付、跨席拒绝、旧 revision 拒绝和并发 accept/reject 仅一笔生效。M0 独立验收另按后续工单执行。
