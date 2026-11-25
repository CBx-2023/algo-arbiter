# 批 16 · Codex：M1-10 的准备工作（不碰真实系统账户）

M1-8 已验收合入（Claude 独立重跑 C4，结果一致），M1 的运行条件记为 D-009。M1-10 要把第一个 host_restricted 席位放到 macOS 上：先读 `docs/ops/m1-10-prereqs.md`。worktree / 分支：`sapper-lab-wt/m1-seat-prep` / `m1-seat-prep`。目录所有权：`lab/daemon/`、`ops/seat/`、`docs/reports/M1-10-prep.md`。

1. **socket 权限按方案 (b)**：每个席位一个独立的组；socket 属主为主用户，属组为该席位的组，权限 `0660`；socket 目录放在主目录之外（例如 `/Users/Shared/sapper-lab-seats/`），只开放穿越权限。守护进程继续用内核提供的对端 UID 核对身份（已实现）。不需要常驻 root 进程。
2. **建用户脚本 `ops/seat/create_seat_user.sh`**：用 `dscl` 建一个隐藏的普通用户，主组为独立的新组，**不加入 staff**；HOME 设为 0700；建 socket 目录；把主用户加入该席位的组。**默认只打印将要执行的命令**，加 `--apply` 才真正执行；需要 sudo 的每一步都写明原因。**不要在本机执行 `--apply`**：这一步由用户本人执行（D-006）。
3. **验收脚本 `ops/seat/verify_seat_isolation.sh`**：以席位用户身份运行，跑 D3 §11 的检查。必须失败的：读主用户主目录、读 L0、连 Docker socket、连别的席位的 socket。必须成功的：连自己的 socket、在自己的工作区读写。
4. **测试**：在 Linux 容器里用两个真实 UID 测方案 (b) 和验收脚本（沿用你在 M1-9a 的做法）；在 macOS 上只跑建用户脚本的打印模式，并把输出附在报告里，供 Claude 和用户审阅。
5. 在合入 main 后的目录上跑完整 CI，全绿再交付。
