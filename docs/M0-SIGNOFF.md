# M0 签字记录

**M0（本地微型闭环）已完成并签字。** 日期 2026-11-25。签字基线：main 上合入本文件的提交；`ci/check.sh` 在该提交上全绿。

## 签字
| 签字方 | 范围 | 记录 | 回避 |
|---|---|---|---|
| agy（非实现者：未参与 WP1、WP8 系列、WP9 系列、WP10 系列） | DESIGN-v1.0 §10 的 C1–C5、C7；C6 的验收脚本与 CLI 门禁；D-002、D-005、D-007；全新克隆按 README 可复现 | `docs/discussion/r16-agy-m0.md`（第一轮，6 项必须改）→ `docs/discussion/r19-agy-m0-signoff.md`（第二轮，同意签字） | WP2 沙箱是 agy 实现的，沙箱隔离部分回避 |
| Codex | C6 的沙箱隔离部分：算法身份不能修改规则、不能写权威账本 | `docs/discussion/r18-codex-m0-sandbox.md` | DockerBackend 是 Codex 写的，相关部分标注为自评 |
| Codex | 裁判服务（WP9）：签发、选取、回执投影 | `docs/discussion/r12-codex-wp9.md` → `r13` → `r14-codex-wp9c.md`（同意签字） | — |
| Codex | 冻结基线 v3.1.1（互操作契约） | `spec/SIGNOFF.md`（R10） | — |

集成负责人 Claude 不为自己实现的部分签字（WP9、WP10、WP2b、各次 notes 修复）；这些部分分别由 Codex（WP9）和 agy（WP10、notes、M0 整体）独立签字。

## 签字时的证据门禁（全部在 CI 中自动执行）
- 冻结清单、重建并逐字节比对、两个独立实现对拍；
- 两个数据集版本的校验（含两个精确求解器重算最优值）；
- 各组单元测试：账本、沙箱、Runner、裁判、notes、数据集、生成器、BGA、Colab 后端；
- Codex 的裁判合规断言 17 项，agy 的 M0 对抗测试 15 项；
- `lab m0 accept`：C1–C7 在本地和 Docker 两种后端上端到端执行，每条都检查不会空成立；
- 全新克隆按 README 操作：`bin/lab doctor` 全部通过，`m0 accept` 7/7。

## 已知限制（签字范围之外，或者只在实测边界内成立）
1. **关闭容差 150 ms（D-005）**：只对本机 Docker Desktop、并发 ≤ 4、截止时间错开 ≥ 75 ms 成立；换主机、换文件共享方式、扩大并发都要重测。
2. **沙箱**：`/output` 的总量上限是按采样止损，不是硬性配额；容器内能看到挂载元数据中的合成路径标记（r18）。`local` 后端以宿主用户身份运行，只能用于受信的开发代码。
3. **attempt 规则（D-007）** 是 M0 Runner 的准入规则，还没写进冻结规范。
4. **不在 M0 范围内**：完整的 Ding 问题包与复现矩阵（M1）、Colab 云端后端的正式使用、多 agent 编排与盲化的正式比较（M2）。
