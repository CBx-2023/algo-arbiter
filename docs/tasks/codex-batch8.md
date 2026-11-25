# 批 8 · Codex（WP8e 交付后接着做）

| 项 | 产出 | 优先级 |
|---|---|---|
| M0-C6R：独立复核 M0 中依赖沙箱的部分 | `docs/discussion/r18-codex-m0-sandbox.md`；对抗测试放在 `conformance/review-m0-sandbox/` | **高**（M0 签字的前置条件） |

**背景**：M0 独立验收由 agy 负责（r16），但沙箱（WP2）是 agy 写的，所以 C6"算法不能改规则、不能写账本"以及其他依赖沙箱隔离的结论，由你复核。WP2b（符号链接修复）是 Claude 写的，WP8b 的 DockerBackend 是你写的：评估 DockerBackend 自身时，请写明"自评"。

**范围**：`lab/sandbox/`（WP2、WP2b、WP2c）、`lab/runner/docker_backend.py` 中挂载与权限的部分、`lab/m0/acceptance.py` 的 `c6_algorithm_cannot_tamper`。

**要做的**：
1. 判断 C6 现有的 8 种尝试，是否足以支撑"算法不能修改规则或写账本"。
2. 经 Runner + DockerBackend，以算法身份补充尝试（只用公开接口，小批）：
   - 从 `/proc/self/mountinfo`、环境变量、`/sys` 读出宿主路径或 L0 线索；
   - 写 cgroup 文件；fork 炸弹（pids 上限）；把 `/output` 写到超出配额；用 `/output` 里的硬链接指向 `/input`；
   - 在快照时刻做符号链接竞争（TOCTOU）；冻结期间持续写文件；用超大文件名或很深的目录让宿主侧报错。
3. 每项写明预期、实测、结论。能逃出的，给最小复现和修复建议；修复由沙箱的维护者（Claude）实施。
4. 结论：C6 及沙箱相关部分**能否签字 M0**；不能的话列出阻塞项。
