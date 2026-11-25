# 批 7 · Codex

| WP | worktree / 分支 | 目录所有权 | 优先级 |
|---|---|---|---|
| WP8e 试运行暴露的 Runner / DockerBackend 问题 | `sapper-lab-wt/wp8e-pilot-fixes` / `wp8e-pilot-fixes`（从 main 拉出） | `lab/runner/`、`docs/reports/WP8e.md` | **高** |

依据：agy 的 M0 试运行报告 `docs/reports/WP15.md` §5（问题 #1–#7），以及 Claude 合入时写的附注（在 main 上复跑两轮，36/36 成功）。**先在 main 上复现，再修。** 不改冻结的 `spec/`。

1. **#2 清理**：`DockerBackend._spec()` 把 `solver-bundle/` 递归设为 0555，之后不恢复，导致普通的 `shutil.rmtree(l0)` 失败。attempt 结束后恢复权限，或换成不需要改宿主权限的只读方式。加测试：一次 run 之后 `shutil.rmtree(l0)` 成功。
2. **#3 诊断**：关闭超出容差导致 `infra_failure` 时，`run-outcomes` 要写结构化的 `detail`（F−D、容差、关闭类型）。
3. **#4 入口约定**：`-I` 会忽略 PYTHONPATH，也不把脚本目录或 cwd 加进 sys.path，所以冻结示例 runspec 里的 `["python3","-I","-m","bga.solve"]` 在 DockerBackend 下导入不到 bundle。不改冻结示例；在 DockerBackend 里明确并校验 bundle 的挂载位置和入口约定，以清楚的准入错误代替运行时的 ImportError，并写进报告的"接入说明"。
4. **#5 冷启动吃预算**：现在 D 在容器创建之前就已封存，冷启动的 0.9–5.3 s 被算进求解器墙钟。在冻结协议允许的范围内（manifest 必须在求解器代码开始执行之前封存）给出方案并实现。例如：先创建容器但不启动，再封存 manifest，D = 封存时刻 + wall，然后启动。报告冷启动前后实测的"求解器实际可用墙钟"，并说明与冻结 §8/§9 的关系。
5. **#6 env 静默丢弃**：`DockerBackend.launch` 忽略 Runner 传入的 env。要么按白名单传入，要么显式拒绝并写明理由；不能静默。
6. **#1 补测**：4 并发、CPU 满载的真实求解器（BGA，WP11 的 n6 实例，墙钟 10 s），截止时间错开 ≥ 75 ms，采集 30 次触及截止时间的关闭，报告 F−D 分布，检验 D-005 的 150 ms 是否成立。
7. #7 中你认为值得做的，挑着做，并说明取舍。

全部做完后，在合入 main 后的目录上跑完整 `ci/check.sh`（其中已含 `lab m0 accept`），全绿再交付。
