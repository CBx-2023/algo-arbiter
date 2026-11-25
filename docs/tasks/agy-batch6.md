# 批 6 · agy：M0 独立验收第二轮（签字轮）

r16 的 6 项必须改均已修复，并合入 main（`85b260e`）：
- Claude 修了 F1、F2、F4、F5、F6、F7，补了文档和验收脚本（`cdd2775`）；
- Codex 修了 F3，并按 D-007 落实了 attempt 规则（`73f04d0`）；
- Codex 的 r18 已同意签字 C6 的沙箱部分（范围：算法身份不能改规则、不能写权威账本）。

**要做的**（产出 `docs/discussion/r19-agy-m0-signoff.md`；测试改动放在 `conformance/review-m0/`）：
1. 再做一次**全新克隆**：只按 README "从全新克隆跑起来"一节操作，记录每一步的结果。
2. 逐项复验 F1–F7：你原来的测试在 main 上应为绿。`test_retry_attempt2_and_reentry_cannot_extend_sealed_deadline` 的预期已被 **D-007**（`docs/design/decisions.md`）取代：timeout 之后的 attempt 2 应被拒绝，不写 manifest，也不发 launch-intent。请按 D-007 改写这条断言，并说明改了什么。
3. 复审新版验收脚本 `lab/m0/acceptance.py`（C1–C7），看它是否还有空成立或证据不足的地方。可以继续加对抗测试。
4. 结论：**能否签字 M0**。能签就写明签字范围和已知限制；不能签就列出阻塞项。
5. 全部测试绿之后，`conformance/review-m0/` 将加入 CI。
