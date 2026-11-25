# WP3b · tiny-v1.1 最优参考快照

新发布沿用 tiny-v1 的 6 个实例、规则和全部 12 份正反例，只更新参考成绩。对每个实例，WP4 的完整枚举与 WP13 的 CP-SAT 都重新求解，得到相同目标；CP-SAT 的最优界与见证成本相等。冻结裁判分别重算了归档见证及两个新解的可行性和目标。每 tick 为 0.1 分钟。

| 实例 | 原可行上界 | 已证最优 | 适用下界的最大值 |
|---|---:|---:|---:|
| odd-pair | 10 | 9 | 6 |
| buffer-detour | 8 | 7 | 6 |
| same-machine | 8 | 7 | 4 |
| four-ops | 10 | 7 | 6 |
| circle-unload | 15 | 14 | 10 |
| batch-window | 10 | 9 | 7 |

## 溯源与版本

新 catalog、refs.lock.json 和数据说明书位于 `packages/scheduling/releases/tiny-v1.1/`。各 `refs/<instance>/<rules>/tiny-v1.1/reference.json` 以实际字节摘要固定最优时间表与两份方法证据；两份证据分别保存原 WP4/WP13 `conformance/{enumerator,cpsat}/evidence.json` 中该案例的完整记录。验证器依据已注册输入重新运行两个求解器，允许不同等价最优见证，逐项对照 WP13 的解析下界。此批的 robot、job_chain、discrete_load 适用，batch_load_15min 在六例均不适用。原可行上界保留作对照。

旧 tiny-v1 所引用文件及原快照未改。原发布锁另存 `packages/scheduling/tiny-v1.lock.json`，SHA-256 仍为 `dd8feb62a53f6a47f1ec272b9b1ab8eb6250b4e4ae82889122840f849cd30307`。可查到两个版本的发布索引 `packages/scheduling/releases.lock.json` 的新 SHA-256 为 `482dddef1ec709e2c52bd384d6eb43590158c2163dff60e3ac6a32f4a5620fa1`。新增 schema 只供带最优证据的快照使用。

## 从工作树根目录复验

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python
"$PY" -B -m lab.dataset verify tiny-v1.1 --lock packages/scheduling/releases.lock.json
"$PY" -B -m lab.dataset verify tiny-v1 --lock packages/scheduling/tiny-v1.lock.json
"$PY" -B -m unittest discover -s lab/dataset/tests -v
```

两个 CLI 验证均退出 0，分别输出 `OK tiny-v1.1` 与 `OK tiny-v1`，各重放 6 个实例的 6 份合法见证和 6 份非法见证。11 项回归通过。将 odd-pair 的最优值从 9 改为 8 或 10，并更新 reference、refs.lock 与外层索引摘要后，两次 verify 均退出 1。更强的反例把实际可行的 10 tick 时间表同时写入两份归档、改写 CP-SAT 最优界并重新绑定所有摘要；验收仍因重新求解得到 9/9 而失败。删除一个适用下界再重新绑定也被拒收。

本批只重放 6 个 tiny；证明范围限于 catalog 指定的实例、规则和精确模型。使用已有 ortools 9.15.6755 及 jsonschema，无新增依赖。进入比较/报告时应引用新 refs 快照，历史运行继续引用各自登记的版本。
