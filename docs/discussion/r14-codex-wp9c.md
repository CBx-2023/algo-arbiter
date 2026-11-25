签字：WP9c 可以作为 M0 的裁判签发、选取与回执投影服务。

复审对象为合入 main 的 `8fe7cf1`（WP9c 补丁 `aaff28f`）。按 R13 的三个复验条件，独立合规断言 **17/17 通过**，服务和 notes 自测 **20/20 通过**。全部使用本地临时 L0、冻结 v3.1.1 合成链和固定的 sapper Store `7b75e6f`。本轮没有改服务实现、规范或 Runner。

| R13 问题 | 独立验收观察 | 裁定 |
|---|---|---|
| 临时上限能使赢家从 3 变 5 | 两个正式入口不再接受调用方读取上限；签发按实例上界、已封存上限、32 MiB 取小。原合成链首次和重启后均按预登记 best 选 **seq 3**，重放不产生第二条 selection；缺少一个 accepted 候选的 verdict，则拒绝选取。 | 已解决 |
| 恢复已用身份时缺 key 被当成首建 | 已有三个签发 verdict 后移除临时测试 key，重新构造服务被拒；缺失的 key 不会被补建，原 key_id 字节不变。实现将持久化初始化标志和账本签发历史同时作为依据；正常完整身份重新打开后仍可验证原签名。 | 已解决 |
| 恢复旧版带成绩的 note 被作为干净投影 | 有正确身份但带旧 `lab.status`、`lab.objective` 及旧成绩描述的 fact 被拒；未给这一项写 `note-published`。合法的新建投影、空图重建及同图 crash 后两写者竞争仍通过。旧图可从权威 outbox 重建。 | 已解决 |

**测试修订。** 此次新 worktree 的父版本里缺少 `conformance/review-wp9/test_contract.py`，R13 测试也需要从它导入 fixture。本提交从原审查提交 `8dbf972` 恢复这份文件，保留十二项断言；只改 `test_accepted_raw_limit_and_canonical_come_from_distinct_bytes` 来适配正式 API。该例在登记 manifest **之前**封存 1,024 B 上限：原始可行解及补空白至恰好 1,024 B 的解均重算为 24，raw 摘要不同、canonical 摘要相同且非空。对另一份 1,025 B 的合成 accepted 收据，verdict 为 `resource_limit`，唯一违反项 `R.bytes`，canonical 为空，raw 与 manifest 均指向正确对象。最后这份收据刻意模拟上游给到边界外的字节，用于验证裁判自身限额；不是对 Runner 准入行为的声明。

**复跑。** 在已初始化固定依赖的仓库根目录，使用项目 Python 3.12：

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python
"$PY" -B -m unittest discover -s conformance/review-wp9 -v
"$PY" -B -m unittest -v lab.referee.test_referee lab.notes.test_notes
```

独立套件实测 `Ran 17 tests in 8.358s / OK`；未初始化子模块的分支上用 `WP9_REVIEW_SAPPER` 指向主仓的同提交 Store。服务自测在临时源码镜像中挂入该固定依赖，返回 `Ran 20 tests in 10.430s / OK`。两者退出码均为 0。可把第一条加入 CI。

**签字边界。** 此结论覆盖 R12/R13 发现的服务契约、单机受信 L0 和身份完整备份/明确拒收不完整恢复的路径。graph 是身份回执的投影；核验成绩仍须读账本。跨机密钥轮换、外部密钥托管、断电恢复、Runner 的冻结时延与容器隔离各自独立验收。上述范围内无剩余阻塞项。
