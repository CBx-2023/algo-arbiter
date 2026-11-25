# WP1 · L0 本地持久化与账本

`lab.ledger` 是只依赖 Python 标准库的 POSIX 本地库，面向同一受信 OS 身份下的 Runner、裁判和发布器。写入返回前完成所需的文件与目录同步；每个 Ledger 在打开时自动恢复和核验。生产 L0 路径由调用方提供，放在受信本地磁盘，不能选仓库、同步盘或公共临时目录本身。

## WP8 / WP9 接口

```python
from lab.ledger import Ledger, IntegrityError

store = Ledger(l0_root)
raw_digest = store.put(candidate_bytes)
assert store.get(raw_digest) == candidate_bytes
status = store.append("receipts", signed_receipt, receipt_key)
statuses = store.append_batch([
    ("verdicts", signed_verdict, verdict_key),
    ("note-outbox", {"verdict_key": verdict_key}, note_key),
])
counts = store.verify()
```

- `Ledger(root)` 建立或打开专用 0700 目录；`put(bytes)` 返回 `sha256:<64 个小写十六进制字符>`，按原始字节寻址。重复 put 重新校验已有文件并复用。每次 get 均校验摘要；缺失或损坏报 IntegrityError。
- `append(stream, record, key)` 接收 JSON 对象和流内唯一非空字符串键。首次返回 new；相同规范存储字节返回 existing；同键不同字节返回 conflict，先前记录不变。幂等键应取冻结协议中的逻辑身份（例如 run、attempt、capture_id 的无歧义编码）。库本身不签名、不解释 schema。普通 JSON 序列化只是账本存储格式；签名字节、解的 raw/canonical 摘要仍由冻结协议负责。需要精确保留原始字节时使用 put。
- `append_batch(items)` 输入三元组如上，按输入次序返回状态。任一冲突时全部返回 conflict，整批不发布。适合原子提交 verdict 与待发布 note；外部系统消费 outbox 时须使用同一个幂等键，此库不会代替外部系统写入 note。
- `records(stream)` 返回按发布顺序排列的已核验 JSON 快照。空流返回空列表。`verify()` / `recover()` 返回各流的记录数。遇到已提交文件的篡改或截断报 IntegrityError，不静默重画审计历史。
- 流名限 ASCII 字母、数字、下划线、点、横线，首字符为字母或数字，最多 128 字符。对同一 L0 的读写使用同一进程间文件锁；CAS 对象发布后不可变，get 可无锁核验。

## 写入与恢复

CAS 以同目录临时文件、文件 fsync、原子替换、父目录 fsync 发布。流是每流一个只追加 JSONL，行内有顺序号、业务键、负载摘要、前项摘要与本项域分隔哈希。SQLite 的持久事务把键索引、流头（长度、序号、末项哈希）和精确待发布字节一起提交。流头独立于 JSONL，因此即使删除的是完整的最后一行，也能检测到。提交后补写相应流并 fsync 文件及目录，全部持久化后才清理待发布意图。库内读者持同一把锁，因此看不到批次中间态。

断点在意图提交之前，CAS 中可能留下没有引用的对象；调用方重试原请求即可。断点在意图提交之后，恢复只允许在已知偏移后补齐与授权后缀逐字节一致的前缀。之前的记录丢失、错误字节或未经登记的新增内容均报错。恢复最后核对所有已提交流、索引和所引用对象。

## 小批验收

从干净的本分支 worktree 根目录运行：

```sh
/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python -m unittest -v lab.ledger.test_ledger
```

实测 6 项测试全部通过（退出 0，约 14 秒）。10 条冻结链路记录（5 receipts、3 verdicts、1 close、1 selection）首次全部 new；关闭并重开后完整重放 **3 次**，每轮全部 existing，流字节前后相同。6 个并行进程争写同一键只有 1 条共享记录，6 个不同键均保留。

使用真实子进程 SIGKILL，在 **5 个断点各跑 20 次，共 100 次**：对象持久但无提交意图、意图/索引已提交但未写流、流尾只持久化一半、verdict 流已持久而 note 未写、两流已持久但意图尚未清理。每个试验从带既有记录的新根目录开始；重启、核验、重试后业务键仍各一条。另证改流内键、删完整末行、删整流、删负载或伪造额外尾部均被拒。

## 限制与下一步

结论针对本地进程崩溃和受信文件系统。SQLite 流头与 CAS 都在同一 L0；有权同步回滚整个 L0 的主体不在哈希链的检测能力内。需要对抗整卷回滚时，另存独立受信 checkpoint。普通备份应在写者静止时取完整目录，不单拷 JSONL。启动及显式核验为全量读；本轮未作大规模吞吐或断电实测。下一步由 WP8/WP9 接真实业务键并做跨服务 outbox 重放验收。
