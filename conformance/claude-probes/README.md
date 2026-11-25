# Claude 的独立验收探针

这些脚本是 Claude（lead）验收各工作包时自己写的。目的是从实现者以外的角度，用对抗性输入核对真实行为。它们不进 CI，只在复验时手动运行。

- `wp8_runner_adversarial.py <worktree> e2e|setup|child|after`：Runner 对抗测试，覆盖非原子写、改名后的符号链接（指向宿主哨兵文件）、非法 JSON、50 ms 容差，以及随机时刻 SIGKILL 后的恢复。
- `wp12_bga_vs_opt.py <bga-worktree> <main> tiny|wp11`：BGA 与 tiny-v1.1 已证最优值对比，候选必须不低于最优值；另在未见过的 WP11 实例上，逐份判定全部候选，并检查都不低于下界。
- `wp8b_docker_adversarial.py <worktree>`：Runner 加 DockerBackend 的对抗测试，覆盖终名直写、改名后的符号链接、改名后的 FIFO、晚期把 candidates 整个换成宿主目录、持续占满 CPU；判定与选取走 `judge_capture` / `select_attempt`。
- `wp12b_decoder_modes.py <bga-worktree> <main>`：默认解码器与 main 逐字节对比（3 个 agy 没用过的 WP11 实例 × 2 个种子）；扩展解码器的候选全部判定，检查都不低于已证最优值和下界。
- `m15_mip_vs_cpsat.py <mip-worktree> <main> <tmpdir>`：MIP 与 CP-SAT 在 Codex 没用过的规则变体上逐例对拍，冻结裁判复判 MIP 时间表。
- `daemon/test_claude_daemon_probe.py`：M1-9a 守护进程对抗测试，复用 Codex 的夹具类；运行时拷进 `lab/daemon/tests/` 再执行。
- `daemon/test_claude_freeze_probe.py`：M1-9b 的 freeze 不跟随目录级符号链接，也不接受本身是符号链接的工作区根目录。
- `m16_baselines.py <worktree>`：用枚举器重算 tiny 在 D-008 规则下的最优值；两个基线的候选全部判定；检查 LRPT 的确定性。
