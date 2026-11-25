# 批 14 · Codex：M1-8 吞吐与并发扩展实测

M1-9b 已验收合入：Claude 补测了 freeze 对目录级符号链接、符号链接工作区根目录的拒绝，全部通过。worktree / 分支：`sapper-lab-wt/m1-scale` / `m1-scale`。目录所有权：`lab/runner/benchmarks/m1-8/`、`docs/reports/M1-8.md`。

1. 用 Runner + DockerBackend，在并发 1 / 2 / 4 下实测：
   - 吞吐：每分钟完成的 run 数，冷启动和求解各占多少时间；
   - 关闭的 F−D 分布：每档至少 30 次触及截止时间的关闭；
   - 资源：CPU 隔离度，以及容器的内存峰值。
   求解器用 BGA 论文忠实版，实例取 GeneratorSpec v1 `dev/` 中 n=6 和 n=10 的实例，墙钟 10 s；截止时间错开 ≥ 75 ms（D-005）。
2. 对照 D-005：并发 ≤ 4 时 150 ms 是否仍然成立；给出 M1 正式比较可用的并发上限与容差建议。
3. **小批**：每档 30 个 run 左右，不跑全量。
4. 产出：原始样本（全部保留）、报告、复跑命令。在合入 main 后的目录上跑完整 CI，全绿再交付。
