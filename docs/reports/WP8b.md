# WP8b · Docker 后端、候选读取与裁判交接

`Runner(l0_root, backend=DockerBackend())` 已能用 WP2 沙箱运行已封存的算法，再把同一 L0 中的产物交给 WP9。最终单容器验收使用 3 秒截止和预登记的 50 ms 容差。确认冻结耗时 **F−D=28 ms**，裁判重算 **24 tick**，选中 **seq 1**。分支为 `wp8b-docker`；没有改动冻结规范、WP2 或 WP9 的实现。

## 复跑与实测

在本分支 worktree 根目录运行，需能访问本机 Docker Engine。实测为 Python 3.12.14、Docker Engine 29.6.2，Linux/arm64 镜像 ID 为 `sha256:9c5875fdf3af047b214e3b933c270abc427f71766fea6d8fa93a3cdea50eaed5`。

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python
"$PY" -B -m unittest discover -s lab/runner/tests -p 'test*.py' -v
```

**33/33，退出 0，54.014 秒。** 其中包括继承的 LocalProcessBackend 三个 SIGKILL 断点各 10 次、14 个冻结协议向量，以及下面的新增验收。单独重放后端相关的小批可运行：

```sh
"$PY" -B -m unittest -v lab.runner.tests.test_docker_adapter lab.runner.tests.test_backend_nofollow lab.runner.tests.test_docker_e2e
```

- **真实 Docker → Runner → Referee。** 运行仓库的 sandbox/toy_solver.py，每 200 ms 原子发布一份 g11-none 时间表。最终一轮得到 13 张收据：1 accepted、12 duplicate 指向 seq 1。冻结确认后，通过 Docker inspect 核对 Paused，并独立读取真实宿主挂载目录；相隔 450 ms（超过两次写入周期）的两次观察间，13 个文件和实时收据均未增加。关闭后重入同一运行也未新增收据。协议允许为 F 时已经存在、实时阶段尚未摄入的文件补发 snapshot 收据；不允许把 F 后的写入当作候选。
- **账本交接。** instance、rules 的 JCS 字节摘要等于 manifest 中的引用，并可用 Ledger.get 直接取回。Runner 产出 manifests、receipts 和 attempt-close，尚无 verdict；随后调用 WP9 的 judge_receipt / publish_verdict / select_and_publish。验签通过，verdict 的 manifest 摘要和 selection 的 close 摘要都匹配，verdict 与 note-outbox 均为新写。24 tick 的已签名判定和 seq 1 选取均从账本读回复核。
- **两种后端的父目录替换回归。** 测试用独立临时目录内的随机哨兵，受信测试钩子替换 candidates 目录，并向收件器注入一个过时的列表项，覆盖“列出之后、打开之前目录已换”的情形。两边真实列表均不返回哨兵文件；通过各自后端再次读取旧名字只产生 unreadable，raw_sha256=null。测试核对哨兵字节未改、其内容摘要不在 CAS，并检查 run-diagnostics 中的 candidates/symlink。
- **A5 的三类诊断。** 冻结时识别没有 rename 证明的普通终名（direct_final_name）、符号链接（symlink）、FIFO 等非普通项（non_regular）。两种后端各有一组实测：均不发 accepted 收据，哨兵和直写内容均未进入 CAS，直写文件也不在 Docker 的受信候选快照里。诊断只记相对名称和拒绝原因，不记链接目标或文件内容。
- **恢复归属。** 第二个 DockerBackend 控制器以相同 attempt 重入时取得相同完整容器 CID；按已存证据复核标签、镜像或 CID 不匹配时，拒绝对该容器执行清理。该测试与实际 Docker 冻结共同验证适配路径，未人为中断 Docker daemon 或主机电源。

## 接口与实现

```python
from lab.runner import Runner
from lab.runner.docker_backend import DockerBackend

runner = Runner(l0_root, backend=DockerBackend())
# register / bundle / submit / run / recover 的调用方式与 WP8 相同。
```

DockerBackend 将 manifest 和受信输入映射为 SandboxSpec；容器只得到规定的输入、代码和输出挂载，/work 使用容器内的临时工作区。预算来自已封存的 manifest。attempt 的持久宿主 broker 持有 SandboxHandle，通过带租约校验的本地控制通道提供 launch / poll / pause / confirm_paused / snapshot / usage / kill。冻结请求及确认使用宿主单调时钟，文件通知排空与复制快照的耗时不冒充冻结时刻。usage 包括容器/镜像 ID、cgroup CPU、内存和终止原因；Runner 区分 OOM、CPU、输出容量和墙钟结局。

候选内容必须通过所属后端的 read_candidate。Local 侧在受信目录描述符下逐层 O_NOFOLLOW 打开，校验普通文件、链接数和读前后身份；Docker 实时路径调用 SandboxHandle.read_candidate，并核对原子发布身份。Docker 已冻结后通过 WP2.snapshot 取得受信快照；为避免快照器读取无发布证明的常规候选，适配器仅在已确认停止的目录中临时隐藏这些文件并在正常/异常返回路径恢复原名。链接和非普通项由 WP2 自身拒绝。SnapshotResult.rejected 与分类结果去重后写入独立的 `run-diagnostics` 流，业务键为 run_id/attempt/诊断摘要；未改变 attempt-close、receipt 或候选评分规则。

## 边界

本轮是单并发真机小批。F−D=28 ms 是本轮观测值，不是新硬上限；并发上限、主机/文件共享方式改变后仍需复测。Local 仍仅供受信开发代码使用。本轮复审 WP9 的七个红项另见 `docs/discussion/r12-codex-wp9.md`；正确输入上的闭环成功不能替代这些服务层完整性断言。WP9 修复及后续复验由指挥另行调度。
