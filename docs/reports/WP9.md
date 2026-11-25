# WP9 · 裁判服务（Claude，待独立复审）

`lab.referee.Referee(l0_root)`：判定核心**直接加载冻结的** `spec/schema-v3/ding_m0_ref.py`（判定语义只此一份），checker 摘要就是该文件的 SHA-256，与发布链路中的 checker 一致。在它外面加了生产所需的部分：

| 能力 | 做法 |
|---|---|
| 候选来源 | 只从账本 CAS 按收据的 `raw_sha256` 读取（读取时校验摘要），并核对字节数 |
| 输入核对 | 只判定 `accepted` 收据；收据的 run / attempt 必须与 manifest 一致；instance / rules 摘要必须与封存的 manifest 一致 |
| 资源 | 调用时传入生效字节上限，超出得到 `resource_limit`（R.bytes），canonical 摘要为 null |
| 规范摘要 | 只在严格解析和 schema 都通过时计算，否则为 null（符合 verdict@3 的状态矩阵） |
| 签名 | HMAC-SHA256，密钥在 `<L0>/keys/referee.key`（32 字节随机数，0600，目录 0700）；签名覆盖除 `sig` 外的全部字段，包括 key_id 和 signer |
| 发布前检查 | 每份判定签名前都要通过 verdict@3 schema；只发布本服务签过名的判定 |
| 发布 | `append_batch` 原子写入 `verdicts` 和 `note-outbox`，键为 `run/attempt/seq/checker`，幂等 |
| 选取 | 从账本取本 run / attempt / checker 的判定，先绑定再选取；绑定失败报 BindingError，不写任何选取记录；选取结果通过 selection@2 检查后写入 `selections` |

## 验证（小批）
```sh
/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python -B -m unittest discover -s lab/referee -p 'test*.py' -v
```
7 项测试全部通过：
- 发布链路的同一组输入 → 3 份判定逐字段与发布的一致（除签名块）→ 选中 seq 3；
- 重启后重新判定，连签名在内完全相同，重复发布返回 existing；
- 错接收据与判定 → BindingError，`selections` 为空；
- 篡改判定 → 验签失败、拒绝发布；密钥 0600、目录 0700；
- 未接受的收据、manifest 不符、attempt 不符 → 拒绝；
- 超限 → resource_limit，canonical 为 null；
- **32 个判定阶段的 golden 全部经"账本 CAS → 裁判 → 签名判定"**，status / objective / matches / 违反项与 expect 逐条一致，32 份判定全部发布。

## 待办
- 本服务由裁判作者（Claude）实现，**M0 验收时需要 Codex 独立复审**。
- 与 WP8（Runner）的对接：Runner 写 `receipts` / `attempt-close` / `manifests`，本服务按 run / attempt 读取；对接后做端到端测试。

---

## WP9b · 按独立复审 R-WP9 的修订（Claude）
Codex 的复审（`docs/discussion/r12-codex-wp9.md`）有 4 项必须改，全部接受，冻结规范不改。

1. **权威来源**：新增生产入口 `judge_capture(run_id, attempt, capture_id)` 和 `select_attempt(run_id, attempt)`，所有输入都按身份从 L0 读取：`manifests` 流里该 attempt 唯一的封存 manifest（它的 `checker` 必须等于本裁判的摘要）、`receipts` 流里 Runner 的收据（先过 candidate-receipt@3 校验）、`attempt-close` 流里唯一的关闭记录，以及 manifest.protocol 中封存的选取规则和字节上限（protocol 以摘要封存时，从 CAS 取回）。旧入口 `judge_receipt` 和 `select_and_publish` 保留签名，但调用方传入的副本必须与 L0 记录完全一致，否则拒绝；选取规则不能改，收据集合必须完整。`publish_verdict` 也会复查收据和 manifest。
2. **字节上限在读取前生效**：先 stat CAS 对象，大小必须与收据一致；超限时最多只读 limit+1 字节，判为 R.bytes。上限取封存的 `max_candidate_bytes`，调用方只能收紧，不能放宽。
3. **签名身份**：key 与 key_id 作为一个整体，在 keys/.lock 锁内创建，key 最后落盘，所以在 key 出现之前什么都签不了，中断后下次启动会补完初始化。key 存在之后只能原样打开：用 O_NOFOLLOW 打开，要求普通文件、属主为本用户、权限 0600、长度恰为 32 字节、key_id 格式合法，否则拒绝签名，并提示从备份恢复，**绝不静默换钥**。并发首次启动只会得到一个身份。（实测 macOS 在并发 O_CREAT 时偶尔返回 ENOENT，已加有界重试，30 次复跑 0 失败。）
4. **图投影只放身份**：note 只含 run_id、attempt、seq 和已签 verdict 的摘要，不放状态和目标值，note-outbox 记录同样去掉了这两项。是否需要投影，以**目标图**为准：每次都扫描图，只写缺的 note。所以同一个 L0 投影到新建图或恢复成空的图时，会完整重建。`note-published` 改为按（图身份, note）记账的审计日志。图里已有、但与账本不一致的 note，以及重复出现的 note，都报 `ProjectionError`，不静默接受。

**验证**：裁判测试 13/13，notes 测试 5/5；Codex 的合规断言 `conformance/review-wp9` 由 5/12 变为 **12/12**（Claude 在本分支自跑；请 Codex 独立复验）。真实 WP8 运行（50 ms 容差）走 `judge_capture` → `publish_verdict` → `select_attempt`，选中 seq 1。

## WP9c · 按 R13（R-WP9b 复验）的三项补正（Claude）
1. **字节上限只由封存输入决定**：`judge_capture` 和 `judge_receipt` 不再接受调用方传入的上限，传了就抛 `TypeError`。生效上限为 min（实例字节界, 封存的 `max_candidate_bytes`, 32 MiB），与冻结 §11 一致。同一封存 manifest、同一 checker、同一收据，只会得到一个可发布的判定；R13 演示的"本地调小上限、把赢家从 seq 3 改成 seq 5"已不可能。R.bytes 的测试改为真实封存一个小上限的 attempt。
2. **用过的身份不会被重建**：身份完整后写入 `referee.initialized` 标记。构造时，从账本中已发布 verdict 收集用过的 key_id，作为签发历史。只有"没有标记，也没有任何签发历史"时，缺失的 key 才算首建中断、可以补完；否则停签，提示恢复同一 key_id 的备份，key_id 原样保留。key_id 不在签发历史里的身份也拒绝。
3. **旧格式或被改过的投影明确拒收**：图中已有的 note 必须与纯身份投影完全一致，即字段集合、取值、描述都相同。带 `lab.status`、`lab.objective` 或描述中含成绩的旧 note，报 `ProjectionError`，提示从 L0 重建到新图；被拒的 note 不记入 `note-published`。

**验证**：裁判 14/14，notes 6/6。Codex 的 `conformance/review-wp9` 17 项中 16 项通过；唯一未过的是 R12 的 `test_accepted_raw_limit…`，它仍向发布入口传入调用方上限。按 R13 自己的建议，该测试应改为封存小上限，已请 Codex 更新。
