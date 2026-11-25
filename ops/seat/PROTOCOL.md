# 席位命令 lab · D3 v0.4.1 服务接口

将 [席位版 lab](bin/lab) 放入席位的 PATH。操作员可将其指向的单文件客户端复制为席位可执行的 `lab`（例如 `install -m 0755 lab/daemon/client.py "$DEST/bin/lab"`）。目标应在席位可穿越、由操作员控制的工具目录。这个入口只需 Python 3 标准库；席位可以在自己的工作区执行它。仓库的 `bin/lab` 是操作员侧的 Runner 等管理工具。完整的工作区权限布局见 [WORKSPACE.md](WORKSPACE.md)。

操作员向席位提供四个配置值：`LAB_SEAT_SOCKET`（本席位 socket 绝对路径）、`LAB_SEAT_ID`、`LAB_SEAT_GENERATION`（整数）、`LAB_SEAT_TOKEN_FILE`（私有令牌文件的路径）。可用 `--socket`、`--seat-id`、`--generation`、`--token-file` 显式指定。令牌内容不需要出现在命令行或环境变量里。

```sh
lab task.list
lab task.show --params '{"task_id":"T-dev"}'
lab task.ack --params '{"task_id":"T-dev","revision":1,"attempt":1,"expected_seq":1,"request_key":"ack-1"}'
lab input.list --params '{"task_id":"T-dev","revision":1,"attempt":1}'
```

`lab VERB` 默认参数为 `{}`，也可使用 `--params-file FILE` 或以 `--params-file -` 从标准输入读取单个 JSON 对象。stdout 返回 `{"ok":true,"result":…}` 或 `{"ok":false,"error":"编码","message":"说明"}`。成功退出 0，服务拒绝退出 1，参数解析、传输或客户端错误退出 2。

## 字段与操作

下表的“段”是同一张卡的三个顶层 JSON 字段 `task_id`（字符串）、`revision`、`attempt`（正整数）。“键”是 `request_key`，1–128 字符。“序号”是 `expected_seq`（整数）。同一段、主体、键的成功请求须以完全相同的动词和参数重放，返回原回执。改参数或开始新的操作应换键。收到超时或连接中断后，先用原键重试。

| 动词 | 参数（前述字段直接展开） | 成功返回与下一步 |
|---|---|---|
| task.list / task.show | 无 / `task_id` | 本席位任务，或当前卡、`seq`、状态、可见事件、`dev_run_ids` 和 `budget_usage`；按各计量项读取卡/席位的限额、已用、预留和两者共同的可用量 |
| task.ack / task.start | 段、键、序号 | 领取或开始，返回新 `seq,state,event`。显式开始或首次获准的开发/验收执行会推进序号 |
| task.block / task.unblock | 段、键、序号；block 另需非空字符串 `reason` | 阻塞，或回到记录的 `resume_to`；未领取的卡恢复时仍是 issued |
| input.list | 段 | `inputs` 为卡登记的输入；`catalogs[].catalog` 及 `instances[].name,instance,rules` 为可运行目录与成员。选择这里的摘要交给 dev.run。目录仅来自本卡输入与宿主认可开发集的交集 |
| input.path | 段、`kind,digest` | 卡内输入的约定挂载路径 `path`。是否已经挂载由部署决定；实例发现可直接使用 input.list |
| dev.run | 段、键、`catalog,instance`（摘要）、`entry`（argv 字符串数组）；可选 `path`、`params` 对象、整数 `seed`、正整数 `cpu_seconds,wall_seconds` | 异步接纳，返回 `dev_run_id`。默认从登记工作区打包；绝对路径须在其中。D3 开发执行使用 oneshot，BGA 入口应显式带 `--mode oneshot`，由程序写出 `solution.json`。仅进程结束不足以获得有效判定 |
| dev.result / dev.logs | 段、`dev_run_id` | 轮询 queued/running。终结后结果含状态、判定、目标和用量（视实际签发情况）；日志读取冻结 progress，至多 16 KiB。只有本席位、本段的运行可读 |
| freeze | 段、键；可选工作区内 `path` | 封存草稿，返回 `receipt,artifact,checks` 等。先等本段所有在途运行结算；在 task.done 前，可用新键再冻结。旧键重放仍取回旧回执 |
| report.submit | 段、键、非空文本 `content` | 报告草稿回执，可在 task.done 前以新键修订 |
| task.done | 段、键、序号 | 服务核对本段最新草稿并写入 delivered。之前的 dev/freeze 等操作可能已经隐式开始任务，序号取自当前 task.show |
| deliverable.read | **验收卡的段** | 指定审计员先 ack 验收卡。读取会在 acknowledged 态自动开始验收，返回目标交付的 `receipt,checks,target_seq`、产物和检查内容；冻结代码还含 base64 文件映射 |
| task.accept / task.reject | **验收卡的段**、键、序号、`checks` 摘要；reject 另需非空 `reason` | 将刚读到的 `target_seq` 原样放入 `expected_seq`。服务核对目标工作卡当前段与交付，原子写入目标决定和验收卡完成记录。两张卡的 seq 各自计数 |

时限过后，有效身份仍可重放已经提交的同段同参写请求，或读取本段已接纳运行的结果和日志。新写入会检查卡期限；段或受派人已变时须重新获取当前卡。审批到期、凭据吊销或世代退役时，先恢复合法身份才能访问。

## 常见拒绝与处理

| 编码 | 处理 |
|---|---|
| unauthorized / denied | 分别核对 socket、对端 OS 身份、令牌及世代，或卡分配、角色动词和对象归属；拒绝不会授予额外访问权 |
| stale / conflict | 刷新 task.show；验收另刷新 deliverable.read 中的目标序号。已成功请求用原键原参重放，新操作使用新键 |
| invalid_request / invalid_schema / invalid_entry / invalid_transition / invalid_deliverable | 按返回字段说明校正 JSON、入口、卡状态或交付类型。领取后再执行，首次执行后的序号以服务回执为准 |
| invalid_path / workspace_unreadable / workspace_changed / bundle_limit | 核对登记工作区、专组读权限与文件大小。正在写入的工作区应在稳定后重试 |
| runs_pending / budget_reserved | 尚有在途开发运行或其占用的预留，轮询本卡 dev_run_ids 的结果，再重试 |
| budget_exhausted / expired / closed | 查看 task.show。已硬冻结的席位需操作员按 D3 重派；结果仍按身份和对象归属读取。终态不能追加新交付 |
| missing_delivery | 先按卡的 deliverable 生成 freeze 或 report 回执，然后再通知 task.done |
| not_implemented | 当前服务尚未实现该动词；使用卡上已实现的操作 |
| client_error | 检查本地文件、JSON、socket 和服务可达性；写操作用原键重试 |

## 短期凭据与续期

`seat.register` 的 `expires_utc_ms` 是原批准的绝对上限，登记返回同名字段表示本次凭据租期。每次签发或续期最多 15 分钟。操作员可在注册时明确传 `renew_on_activity:true`；服务将该选择写入 approvals。在到期前最后 5 分钟内，一次已认证且获准的席位调用会将同一凭据延长至“现在 + 15 分钟”与原批准终点中的较早者。例如需等待长作业时，可在原期限前定期调用获准的 dev.result。续期不更换秘密或世代，不改变任务的原回执。

长时间无交互的任务也可由操作员在相同续期窗口通过管理端点调用 `seat.renew`，参数为 `{"credential_id":"…"}`，返回 `seat_id,generation,credential_id,expires_utc_ms`。于窗口之前调用会返回当前到期时间。原批准结束、令牌已过期、吊销或席位已换代时，旧凭据不能复活；操作员可按批准流程登记下一代并交付新凭据。
