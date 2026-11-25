# 批 18 · Codex：M1-10a，第一个真实 agent 席位（container + DeepSeek + 模型网关）

M1-9c 已验收合入：agy 的 19 项对抗测试逐字节未改、全部通过，Claude 的探针也通过。依据 **D-010**（`docs/design/decisions.md`）和 D3 v0.4.1。worktree / 分支：`sapper-lab-wt/m1-seat` / `m1-seat`。目录所有权：`lab/gateway/`、`lab/agents/lite/`、`ops/seat/`、`lab/daemon/`（只限接入所需的最小改动）、`docs/reports/M1-10a.md`。

**key**：在 `~/.sapper-lab/secrets/deepseek.key`（0600）。**绝不**打印、提交、写进日志或报告，也不要复制到其他地方。日志里如需标识，只用 SHA-256 指纹的前 8 位。

1. **模型网关 `lab/gateway/`**：OpenAI 兼容的 chat completions 代理，转发到 DeepSeek。
   - 只有网关读取 key；
   - 按席位签发令牌，令牌与 seat_id、世代号绑定；
   - 以 API 返回的 usage 为准记账，写入账本（每条请求：席位、模型、token 数，不含正文）；
   - 硬上限：每个席位按卡上的 `tokens.limit`，全局按 D-010 的 1,000,000，到上限即拒绝；
   - 只允许白名单内的模型（`deepseek-chat`）。
2. **网络隔离**：用 Docker 的 internal 网络，agent 容器只连这个网络；网关同时连 internal 网络和外网。从 agent 容器内实测：网关可达；其他地址（包括 DeepSeek 官方地址、1.1.1.1）都不可达；容器内找不到 key。
3. **`lab-lite-agent`**（`lab/agents/lite/`）：一个极简的 agent 循环，调用网关，带三个工具：在 `/work` 执行命令（有超时和输出上限）、读文件、调用 `lab` 动词（经挂载进容器的席位 socket）。写一份 agent-adapter@2 描述（protocol 模式，`metering: gateway`），通过 `make_d3.py` 的同类检查。
4. **真实试点（小批）**：签发一张算法卡，目标是在 tiny-v1.1 的 2 个实例上运行 BGA。代码已放在工作区，卡上 dev_runs=3，token 上限 200,000。agent 自己完成"领卡 → dev.run → dev.result → freeze → done"。之后用测试客户端以审计员身份签发验收卡并 accept。报告实际用掉的 token、轮次、每一步的事件链，以及 agent 犯了哪些错。
5. **安全验收**：D3 §11 中 container 席位的全部检查，加上 D-010 的三项安全检查。
6. 在合入 main 后的目录上跑完整 CI，全绿再交付。CI 中**不得**调用真实 DeepSeek：用一个本地的假上游替代；真实调用只出现在第 4 步的一次性试点。
