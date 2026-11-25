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
