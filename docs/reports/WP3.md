# WP3 · tiny-v1 数据集与发布验证

在 `wp3-dataset` 分支发布 6 个手工实例、6 个可行时间表和 6 个有指定失败原因的反例。每个实例的规则、见证、预期与参考文件均以 SHA-256 绑定。给精确求解器的 6 个值是裁判重算的**可行上界**，不是最优标签。

## 重放

从干净 worktree 的仓库根目录运行：

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python
"$PY" -B -m lab.dataset verify packages/scheduling/releases/tiny-v1 --lock packages/scheduling/releases.lock.json
"$PY" -B -m unittest discover -s lab/dataset/tests -v
```

实测均退出 0。CLI 输出 `OK tiny-v1: 6 instances, 6 valid and 6 invalid witnesses`；7 个测试全部通过（约 0.8 秒）。五类篡改的 CLI 子进程均退出 1，在 stderr 指出出错对象：改矩阵、跨规则替换 reference、只改 release 标签、删 schedule、以非法例的期望替换合法例的期望。对错误规则、标签、期望的测试**还更新了父文件中的哈希**，因此失败来自内容/语义校验。额外测试证实将上界改小一个 tick 同样会被拒。采用仓库已有的 jsonschema 与签字参考裁判，无新增依赖。

| case | 作业数 × 每作业工序数 | 可行上界（tick） | 非法见证的预期代码 |
|---|---:|---:|---|
| odd-pair | 2×2 | 10 | C10.batch_duration |
| buffer-detour | 2×2 | 8 | C8.process_duration |
| same-machine | 2×3 | 8 | C4.zero_buffer |
| four-ops | 2×4 | 10 | S.owner |
| circle-unload | 2×2 | 15 | C5.batch_release、V.unload_missing |
| batch-window | 3×3 | 10 | C9.batch_sync |

## 发布布局与消费接口

以 `packages/scheduling/` 为包根。外层 `releases.lock.json` 固定发布名、catalog、refs 快照、数据说明书、元数据 schemas，以及所用冻结裁判/判定 schemas 的摘要。本次锁文件的 SHA-256 为 `dd8feb62a53f6a47f1ec272b9b1ab8eb6250b4e4ae82889122840f849cd30307`。锁应从已批准的 Git 提交或独立可信渠道取得。

读取 `releases/tiny-v1/catalog.json` 的 `entries`。每条含 name、stratum、instance、rules 及 fixtures。每个文件描述符 `{"path": ..., "sha256": "sha256:..."}` 指向包根下的文件；instance 正文及 rules 是规范 JSON，可直接给求解器。取 `fixtures` 中 `kind=valid` 的 schedule 作为求解上界。实例正文不含来源或种子。每个 `refs/<instance-hex>/<rules-hex>/reference.json` 都绑定对应的输入、规则、单位、见证摘要和重算的上界。

`lab.dataset.verify.verify(release: Path, lock_file: Path)` 成功返回 `(实例数, 合法见证数, 非法见证数)`，不一致抛 `DatasetError`。CLI 同时支持明确的发布目录和就近锁文件下的裸发布名。验证时先核对文件，再按冻结裁判注册实例/规则并重放每个见证；逐项匹配状态、目标、claim 一致性及精确违反项（含引用顺序、资源、窗口，忽略可读 message 和诊断列举次序）。期望、引用类型与 release/规则关联也校验。

## 限制与下一步

本次只发布 `tiny`，手工指定路线、载荷与时间。分区用于回归和独立精确对拍，不能推断更大规模的可行率或提升。校验使用发布锁作为信任根；能整体替换所有文件和受信锁的主体不在此文件校验的威胁模型内。

`schemas/reference-v1.schema.json` 已为 lower_bounds、BKS、optimal（含 objective、schedule、method、proof）、paper_reported 预留结构。当前逐例均保持空值，验证器不接受无复核流程的新成绩。WP4/WP13 对拍并给出可复验的证明工件后，由发布者新增 refs 快照、扩展证明验证并锁定新发布版本；不覆盖 tiny-v1 的既有快照。
