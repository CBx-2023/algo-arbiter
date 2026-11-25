# WP8f · 混合 L0 恢复与下一次 attempt 准入

修复分支 `wp8f-recover`。F3 按持久化的后端身份路由；重试准入采用指挥登记的 **D-007**。冻结规范 §8 要求复用同规格的 run_id，§9 定义失败与选取，但没有列出创建下一 attempt 的许可表。D-007 是 M0 Runner 的附加准入策略，不改 `spec/`，也不改变 referee 对单个 attempt 的选胜规则。

## 实际行为

- `Runner.recover()` / `lab run recover --backend local|docker` 保持原有列表接口。本后端已接管的工作返回实际 outcome；异种未结束记录返回 `{"run_id":"…","attempt":1,"state":"pending_other_backend","backend":"DockerBackend"}` 等通知，继续处理队列后方的本后端工作。这些通知不写账、不创建新 attempt、不向另一后端发任何进程控制请求。仍持锁的本后端控制器不会被抢占。
- 从 attempt-plan 判定归属；旧 plan 没记录 backend 时用已封存的 manifest。两者均无，或两者冲突，返回 `pending_unknown_backend`（backend=null），需核对归属。已有 outcome 但尚待清理的 attempt 同样受保护：错后端不能调用 kill，也不能补记 runner-finished。完全结束的同 attempt 重入仍返回原 outcome。
- 新 attempt 的判断在 run_id 锁内、写任何计划/意图/文件之前完成。上一 attempt 必须有权威 infra_failure 结局且清理完成，编号连续，首个总截止与既有已封存截止中较早者仍在未来。completed、timeout、crashed、oom、killed_budget、cancelled 或缺失的权威结局均不能用于新建。历史链若已包含非 infra_failure 尝试，也不再增开。恢复只处理既有尝试，不自动增加编号。
- 合法重试继承原始 boot 和 UTC/单调时钟映射，总截止不变，新的 manifest.deadline_ms 不晚于任何既有封存截止。宿主重启后若不能恢复原单调时钟，不据新的 wall clock 续期。此策略管新建；不删除、重写或重新解释旧版本已发布的历史判定和 selection。

## 复现与验证

1. 在未改的 main `c4ff638` 上，独立运行 agy 原 F3 CLI 测试，两个控制器均由真实 SIGKILL 中断；Local 恢复遇 Docker 计划以退出码 1 报 `recovery requires the original backend`。另一条真实短例在截止前正常完成，再运行同一 run_id 的 attempt 2，得到 `[(1, selected), (2, selected)]`。
2. 本分支的 5 项针对性回归全部通过：混合 Local/Docker 真进程恢复（含 pending 通知、两个原截止均不变）；旧记录路由和仅清理时的保护；已成功运行只能保留一个 selection；各非基础设施结局的无副作用拒绝；infra_failure 清理前拒绝、到原 D 的边界拒绝、预算剩余时显式重试成功。拒绝路径对比前后各流记录数；正常重入也不新增记录。
3. 在从当前 main 建立并合入 WP8f 的临时干净目录中，单独重放 r16 分支的原始 `TestC4RecoveryAndSinglePublication.test_mixed_local_and_docker_interrupted_runs_must_both_recover`，**1/1，退出 0**。旧版 r16 的另一条断言曾期待 timeout 后生成 attempt 2 的 manifest；D-007 已明确应改为拒绝且不发出 launch-intents，按指挥分工由该独立测试的维护方更新。WP8f 未改 agy 的审查测试或指挥的 m0-fixes 实现。

复跑本分支新增的回归：

```sh
/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python -B -m unittest -v lab.runner.tests.test_recovery_policy
```

## 完整集成验收

使用最新 main `6dfc2f3`（含 D-007）与实现提交 `04ef8b7` 创建临时合并检出 `477d592`，固定 deps/sapper=`7b75e6f`。未在 main 工作树执行合并或推送。WP8f 分支并入同一 main 后，已比对除本报告外的整棵已提交 Git tree 与测试检出一致。

`PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python bash ci/check.sh` **退出 0**。Runner **61/61**，冻结调度 33/33、协议 14/14、WP9 复验 17/17；数据集、账本、沙箱、生成器、两套精确求解器、BGA 等既有检查通过。实际执行的 Docker 路径 `lab m0 accept` 为 **C1–C7 全 PASS**；251 个冻结文件哈希正确。其余六项 r16 修复仍归指挥，本报告不替它们签字。
