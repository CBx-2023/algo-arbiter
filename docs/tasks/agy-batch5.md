# 批 5 · agy

| 项 | 产出 | 优先级 |
|---|---|---|
| M0-IA M0 独立验收（你不是 WP1/WP8/WP9/WP10 的实现者） | `docs/discussion/r16-agy-m0.md`，对抗测试放在 `conformance/review-m0/` | **高** |
| R-D3v2（agy） | `docs/discussion/r17-agy-d3v2.md` | 低 |

## M0-IA
1. 从 main **全新克隆**（`git clone` 到临时目录，初始化子模块），只按 README、`docs/reports/WP10.md` 和 `bin/lab --help` 的说明，跑 `bin/lab m0 accept`。记录：文档能否让新人独立跑起来，结果是否 7/7 PASS。
2. 逐条读 `lab/m0/acceptance.py` 的 C1–C7，判断每条检查**是否真的证明了** DESIGN-v1.0 §10 的对应条件。重点找这几类问题：空成立（例如数据为 0 时也通过）、只测了正路、证据不足、和条件的原意不符。
3. 在 `conformance/review-m0/` 写对抗测试，只用公开的 CLI 和 API，专门去破坏 C3–C7 声称的性质。例如：判定发布了两次、截止时间被延长、幂等被绕过、算法从沙箱里写到 L0、投影出现重复或成绩泄露。能构造出反例，就给最小复现。
4. 结论：**能否签字 M0**；不能的话列出阻塞项。WP2（沙箱）是你实现的，C6 中依赖沙箱隔离的部分，请明确写"回避，交由 Codex 复核"。

## R-D3v2（agy）
读 D3 v0.2（`docs/design/d3-agent-integration.md`，§0 是对照表）和 Codex 的 R15。只回答：你在 R12 提的 5 项必须改，是否都已解决？`adapter-agy.json` 是否与你本机实测一致？
