# R-WP9 · 裁判服务与图回执适配器独立复审

**暂不签署 WP9 的 M0 服务验收。** 冻结裁判的调度判定、签名覆盖和账本批写在本轮小批中表现正确。关键分歧在发布边界：一个受信调用者传错收据、manifest、close 或选取方式，服务仍可能签发或发布自洽但不属于该项实验的结果。应在调用冻结判定器前按身份从权威流取数，保留现有冻结规范。

审查对象为 `lab/referee/service.py`（32c66a5）和 `lab/notes/adapter.py`（011e129）。我先独立核查代码、原有测试、§7/§9/§10 及设计 §3，未采用 WP9 报告的结论。验证只使用公开 API、临时私有 L0、冻结的合成 g11 候选及本地固定版本的 Store。下列“发布”均指测试目录里的记录；未启动任何求解器、外部服务或真实会话。

## 必须改

1. **从同一份权威 manifest 和 Runner 收据签发判定。** `judge_receipt` 查 status、run/attempt、实例/规则摘要，读取 CAS 后核对长度（service.py:71–83），这些都应保留。但它不查 L0 的 manifests、receipts 流，也不核对 manifest.checker 与本机裁判摘要。测试里 CAS 有合法候选，但 receipts 和 manifests 流均为空，服务仍成功签发并发布；另一例已登记的 manifest 指定不同 checker，服务仍以当前 checker 签发。这里的问题是受信服务之间的数据接错，测试没有模拟不受信用户访问 L0。生产入口应按 run_id/attempt/capture_id 取得不可变记录，断言 receipt@3 schema、status、seq、实际字节计数、instance/rules/checker 与 manifest 一致，签名前从 manifest.protocol 派生文件上限。纯计算 helper 可以接收已验证的输入，但发布入口应强制来源。失败不得产生 verdict/outbox。（独立测试 `test_signed_publication_requires_runner_receipt`、`test_sealed_checker_mismatch_is_rejected`；规范 §7.1。）
2. **选胜使用封存的规则、关闭记录和完整收据集合。** `select_and_publish` 接受调用方传入的列表、close 与 rule，只读本机已发布的 verdict（service.py:115–128）。冻结附件对“已知的这一组输入是否配对”确实给出 S.binding：调换候选原始摘要被拒，selections 保持空。它无法由这些参数证明该组输入来自本 attempt 的权威记录。测试先完整登记三类 Runner 对象并发布判定，再分别请求一个与预登记 best 相冲突的 last 规则、同 run/attempt 但不同 snapshot_id 的关闭副本，两次服务均接受。冻结链中两个可行解均为 24，best 应选 seq3、last 会选 seq5。建议新入口只取 run/attempt，从 L0 的 manifests / attempt-close / receipts 取数据，按 seq 排序、校验完整性，用 manifest.protocol.selection；若 close 缺失则等待或返回明确错误。沿用 frozen.bind/select，不在 WP9 里另写选胜算法。幂等冲突应返回失败或既有选取；当前会把未写入的候选 selection 和 conflict 一起交还给调用方，接口需声明不可当作已发布结果。（测试 `test_selection_obeys_sealed_rule`、`test_selection_rejects_close_from_different_snapshot`、`test_binding_diagnostic_precedes_publication`。）
3. **密钥和 key_id 必须作为一个完整的身份恢复。** service.py:31–43 的首次创建默认使用 32 个随机字节、0600 私钥文件和 0700 keys 目录。已有文件重新打开时只查权限位，实测零长度的临时私钥仍能被构造器加载。当前两文件间还存在中断窗口：key 已创建、ID 尚未落盘时，下一次启动跳过初始化，然后读取缺失 ID；并发首次创建也未序列化。采取初始化锁与原子发布同一身份记录，打开现有记录时由受信目录描述符读取，核查普通文件、所有者、私钥长度和合法 ID；不完整或不匹配时停签并要求恢复已备份身份，不能静默换密钥。补首建并发、创建中断、已有空/短 key 等回归。不要在日志或测试失败输出中显示密钥字节。（测试 `test_incomplete_key_is_rejected_on_reopen`。）
4. **明确图投影的内容与可重建性。** 设计 §3 的图 note 只应持有 Run/比较身份与回执摘要；adapter.py:58–63 却将目标值及状态写到描述和结构化字段。临时图实际出现 `lab.objective`，现成的 notes 测试甚至要求复制该数字。这会使读取工作记忆的一方无需查权威记录即可看到运行级分数。请优先依已冻结的研究设计缩小投影；若确实希望向某些角色披露成绩，应另经决定并定义角色/揭盲时点。另一个独立问题是 note-published 只按业务 key 记完成（adapter.py:45–56），不区分目标图与世代：同一 L0 正常投影到图 A 后，在新建的空恢复图 B 重放，B 实际得到 **0/3** 条应有 note。要么以稳定 graph_id/世代作为投影幂等范围，要么显式支持从账本重建投影，并核实目标图真实存在且内容匹配。此问题不否定同一图上现有崩溃自愈路径。（测试 `test_graph_projection_only_carries_receipt_information`、`test_rebuild_into_restored_empty_graph`。）

## 建议改

- **限制在读取之前生效。** service.py:80–89 先对 CAS 对象整体 `ledger.get`，再把全部字节交给冻结 judge；Ledger.get 通过 read_bytes 实现（lab/ledger/store.py:158–166）。因此 R.bytes 可以保证判定的语义，不保证在拿到错误元数据时裁判进程的峰值读取量已受限。正常情况下 Runner 已做准入；服务端仍应依权威收据/实例上界先做长度校验，必要时有界读取并边读边核摘要。对已通过结构检查的解才生成 canonical，保留阶段失败时的 raw 摘要。独立测试用同一解加尾换行，验证 raw 不同、canonical 相同，二者目标均为 24；限额低于候选 1 B 时确实报 R.bytes、canonical=null。此处的低限额是参数行为测试，不是一个经过正常 Runner 展开的父作业。
- **让投影的恢复依据也可核对。** adapter.py:47–57 只核 `kind=note` 与 `lab.note_key`，同 key 多条时会覆盖字典项。重放可将图节点的来源、摘要和类型化身份与 outbox 期望对照；重复、不一致或外部还原过旧图时，返回明确的投影不一致状态。单写者锁是 L0 内的协作锁，应规定同一个目标图使用同一受信锁身份。服务目前先对 verdict 签名再做 schema 预检（service.py:97–100）；外部只拿到通过预检的记录，建议写清顺序，并为读回的已发布判定保留/复核签发者身份映射。
- **区分仅服务内存调用与可签发接口。** 原有 tests 会直接构造精简 receipt、manifest，适合检验判题器；建议另设 WP8→WP9→notes 的集成门禁，回答“该判定是否来源于真实、唯一的接受事件”和“调用者拿到的是不是已发布的 selection”。这样可以保留离线 helper 测试与原来十个正回归，不把任意字典提升为权威输入。

## 可以保留

| 复审项 | 小批实测 |
|---|---|
| 签名覆盖 | 用新建临时 L0 的演示身份独立重算 HMAC(JCS(verdict 去掉 receipt.sig))，一致。签名后的 run_id、manifest、objective，以及 receipt 内的 signer/key_id/alg/covers 改动均不能通过 verify_signature。重开同一完整 L0 后原签名仍有效。 |
| 签发前判断与 raw/canonical | 原测试覆盖非 accepted、输入摘要或 attempt 不匹配、32 个 judge 阶段 golden；新增测试确认规范摘要不随末尾空白变化、raw 摘要按字节区分、R.bytes 不产生 canonical。 |
| 原子发布与幂等 | verdict 与 note-outbox 使用同一次 Ledger.append_batch。预置一个相同键但不同内容的 outbox 记录，实际返回两个 conflict，未出现独立的 verdict 半条记录。原有测试覆盖新写和重启后幂等重放。 |
| S.binding 正常路径 | 两份已接受收据的候选摘要错接，原有与独立测试均在发布 selection 前被拒。 |
| 同图崩溃恢复和单写者 | 一条图 fact 已写、note-published 尚未记时中断；启动两个独立进程等待同一开闸信号，竞争同一个 L0 与目标图。完成后除已写 fact 外共新增 2 条，图上仅 3 个不重复回执，账本也恰有 3 条投影确认。此验证是测试注入的调用中断，不是断电测试。 |

## 复跑与复验门槛

基线服务自带的 tests 在临时目录用主仓相同固定提交的 sapper Store 重放，**10/10 通过，退出 0**。新增的 [合规断言](../../conformance/review-wp9/test_contract.py) 共 **12 项，当前 5 通过、7 失败，退出 1**。红项是应由发布服务满足的预期，不用 expectedFailure 掩盖。使用已初始化子模块的 worktree 可省略下列环境变量；source 仅用于读固定 Store，不修改子模块。

```sh
WP9_REVIEW_SAPPER=/Users/hihi/Projects/Search/sapper-lab/deps/sapper/lib/sapper.py \
  /Users/hihi/Projects/Search/sapper-lab/.venv/bin/python -B -m unittest discover -s conformance/review-wp9 -v
```

建议复验条件：缺失或矛盾的上游权威记录均不能产出新签名/选取；正常链仍选 seq3；截短密钥不得启签；只含回执的图在同图崩溃恢复与合法恢复目标图两种情形下均能对齐账本。修正范围在服务与投影层，冻结的调度协议无须改动。
