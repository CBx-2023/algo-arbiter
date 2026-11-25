# WP2 Report — 求解器沙箱 + 隔离验收

- **Branch / Worktree**: `wp2-sandbox` (`/Users/hihi/Projects/Search/sapper-lab-wt/wp2-sandbox`)
- **Owned Paths**: `sandbox/`, `lab/sandbox/`, `docs/reports/WP2.md`
- **Host / Runtime Environment**: macOS (Docker Desktop 29.6.2, Linux VM `linux/arm64` / `aarch64`, 18 vCPU, ~8 GB RAM, cgroup v2, Unix socket `/Users/hihi/.docker/run/docker.sock`)
- **Python**: `/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python` (Python 3.12.14, **pure stdlib** — zero third-party packages added by WP2)
- **Solver Image**: `sapper-lab-solver:v1` (`sha256:9c5875fdf3af047b214e3b933c270abc427f71766fea6d8fa93a3cdea50eaed5`), base pinned to `python@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2` (Python 3.12.13, `linux/arm64`)

---

## 1. 做了什么

### 1.1 硬化求解器镜像（`sandbox/`）
- [`sandbox/Dockerfile`](../../sandbox/Dockerfile)：
  - 锁定 `python@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2`；
  - 构建期清除镜像内所有 setuid/setgid 位（`find / -xdev -perm /6000 -type f -exec chmod a-s {} +`）；
  - 固定非 root 运行账户 `solver`（`UID=10001`, `GID=10001`, `shell=/usr/sbin/nologin`, `HOME=/work`）；
  - 预建挂载点 `/input`（`0555`）、`/solver`（`0555`）、`/output`、`/work`、`/tmp`，`ENTRYPOINT []`。
- [`sandbox/build.sh`](../../sandbox/build.sh)：一键构建 `sapper-lab-solver:v1`。
- [`sandbox/toy_solver.py`](../../sandbox/toy_solver.py)：anytime 协议玩具求解器，按设定间隔原子写入（`.tmp -> fsync -> os.replace`）`/output/candidates/cand_NNNN.json` 及 `/output/progress.jsonl`。

### 1.2 宿主侧 Python API（`lab/sandbox/`，供 WP8 Runner 调用）
全部使用 Python 标准库，通过 Unix Domain Socket 直连 Docker Engine HTTP API（无子进程 `docker` 轮询开销、不向容器 cgroup 注入额外进程）：
- [`lab/sandbox/spec.py`](../../lab/sandbox/spec.py)：数据模型与安全边界校验
  - `SandboxSpec`（`entry`, `input_instance_path`, `input_rules_path`, `output_dir`, `params`, `resources`, `solver_bundle_dir`, `image`, `cpu_seconds`, `wall_seconds`, `memory_bytes`, `cpus`, `work_bytes`, `output_bytes`, `max_single_file_bytes`, `tmp_bytes`, `pids_limit`, `env`, `labels`, `auto_enforce`, `on_budget_exceeded="kill"|"pause"`, `poll_interval_s=0.025`, `forbidden_l0_roots`, `docker_socket`）
  - `validate_resource_relpath()`：严格执行 `spec/d2v3-schema.md` §12 规则（禁止前导 `/`、禁止 `.` 开头段、禁止 `..`、禁止空段、最多 16 段）
  - 宿主路径护栏：启动前校验并拒绝 Docker socket / `.docker`、宿主 `$HOME` 以及 `forbidden_l0_roots` 下的任何路径。
- [`lab/sandbox/docker_api.py`](../../lab/sandbox/docker_api.py)：Unix socket Docker Engine 客户端（`create / start / inspect / stats_oneshot / pause / unpause / kill / remove / container_logs` + Docker multiplexed 日志解复用）。
- [`lab/sandbox/runtime.py`](../../lab/sandbox/runtime.py)：
  - `build_solver_image(tag="sapper-lab-solver:v1") -> str`
  - `ensure_solver_image(tag="sapper-lab-solver:v1") -> str`
  - `launch(spec: SandboxSpec) -> SandboxHandle`：
    1. 为本次运行创建**仅包含当前单一实例**的只读暂存目录（`instance.json`, `rules.json`, `params.json` 及可选 `resources/`），以 `ReadOnly: true` 绑定到 `/input`；
    2. 容器硬加固：`User="10001:10001"`、`NetworkMode="none"` + `NetworkDisabled=True`、`ReadonlyRootfs=True`、`CapDrop=["ALL"]`、`SecurityOpt=["no-new-privileges:true"]`、`PidsLimit`、`Memory == MemorySwap`（禁 swap，精确触发 OOM）、`NanoCpus`、`Ulimits=[fsize]`、`Tmpfs={"/work": "rw,nosuid,nodev,mode=1777,size=...", "/tmp": "rw,noexec,nosuid,nodev,mode=1777,size=..."}`；
    3. 宿主后台监控线程每 `25ms` 调用 `GET /containers/{id}/stats?stream=false&one-shot=true` 读取 cgroup v2 `cpu.stat` 与内存高水位，并监控 `/output` 字节数；超出 `wall_seconds` / `cpu_seconds` / `output_bytes` 时按 `on_budget_exceeded` 终止或冻结，并记录 `termination_reason`（`"exited" | "wall_limit" | "cpu_limit" | "memory_limit" | "output_limit" | "killed" | "paused"`）。
  - `SandboxHandle` 方法：
    - `poll() -> SandboxState`
    - `wait(timeout_s=None) -> SandboxState`（阻塞直到自然退出、预算终止或显式冻结完成）
    - `pause() -> PauseRequest`（调用 Docker cgroup v2 freezer `POST /containers/{id}/pause`）
    - `confirm_paused(timeout_s=10.0) -> PauseConfirmation`（轮询 `State.Paused` 直到确认冻结或已退出，返回 `requested_at_utc`、`confirmed_at_utc`、`latency_ms`、`basis="cgroup_freezer"|"already_exited"`，并在冻结态采一次最终 `cpu.stat`，同时冻结 `wall_seconds` 计时终点）
    - `list_live_candidates() -> list[Path]`（过滤 `.tmp` 与 `.` 开头临时文件，按字节序排序）
    - `snapshot(dest_dir: Path, *, allow_live: bool = False) -> SnapshotResult`（默认强制要求已冻结或已退出；原子复制到 `dest_dir` 并计算每个文件的字节大小与 `raw_sha256`）
    - `usage() -> ResourceUsage`（`cpu_seconds`, `user_cpu_seconds`, `system_cpu_seconds`, `throttled_seconds`, `memory_current_bytes`, `memory_peak_bytes`, `memory_limit_bytes`, `wall_seconds`, `pids_current`, `output_bytes`, `oom_killed`, `samples`, `source="cgroup_v2_cpu_stat"`）
    - `read_logs(max_bytes=65536) -> tuple[bytes, bytes]`
    - `kill(force=True, remove=True) -> SandboxState`（支持上下文管理器 `with launch(spec) as handle:` 自动清理容器与单实例暂存目录）。

> 注：未创建或修改 `lab/__init__.py`（利用 PEP 420 命名空间包），确保与 WP1/WP3/WP8 合并零冲突。

---

## 2. 验证命令与结果

在干净的 worktree `/Users/hihi/Projects/Search/sapper-lab-wt/wp2-sandbox` 中执行：

| 检查项 | 命令 | 退出码 | 结果摘要 |
|---|---|---|---|
| 镜像构建 | `./sandbox/build.sh` | `0` | 构建 `sapper-lab-solver:v1`（`sha256:9c5875fdf3...`） |
| 单元 + 隔离 + 预算 + 玩具求解器集成测试 | `/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python -m unittest discover -s lab/sandbox/tests -v` | `0` | **8/8 OK**（耗时 `7.237s`） |
| 小批基准实测（3 项） | `/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python lab/sandbox/bench_wp2.py` | `0` | 玩具求解器、30 次冻结延迟、5s CPU 误差全部通过 |
| 冻结基线一致性检查 | `PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python ci/check.sh` | `0` | `ci: OK (251 frozen files)` |

### 2.1 容器内隔离验收结果（以 UID `10001` 求解器身份实测，全部失败/受阻）
由 `test_isolation_acceptance_from_solver_process` 在真实容器内执行并断言：
1. **进程身份与特权位**：`uid=10001`, `gid=10001`, `CapEff=0000000000000000`, `NoNewPrivs=1`。
2. **写 `/input`（与写根文件系统 `/`）**：失败（`EROFS`，且 `/input` 仅含当前单实例 `["instance.json", "params.json", "rules.json"]`）。
3. **访问网络**：失败（直连 `1.1.1.1:80`、`8.8.8.8:53` 与 DNS 查询 `example.com` 全部报网络不可达/解析失败，`NetworkMode=none`）。
4. **读宿主路径与 L0 哨兵文件**：失败（无法读取宿主 L0 哨兵、宿主 `$HOME`、`/Users`、`/etc/shadow`）。
5. **找 Docker socket**：失败（`/var/run/docker.sock`、`/run/docker.sock`、`/docker.sock` 均不存在）。
6. **提权**：失败（`os.setuid(0)` 报 `EPERM`，`su`/`sudo` 不可提权，镜像内 setuid/setgid 二进制数量 = `0`）。
7. **可写目录限额**：`/work`（8 MiB tmpfs 写 12 MiB 触发 `ENOSPC`），`/output`（单文件 `RLIMIT_FSIZE` 触发 `EFBIG`；总目录字节超限由宿主监控触发 `termination_reason="output_limit"`）。

### 2.2 预算强制测试结果
- **墙钟预算**（`wall_seconds=0.8` 跑 `sleep(30)`）：`termination_reason="wall_limit"`，`running=False`。
- **CPU 预算**（`cpu_seconds=0.8`, `cpus=1.0` 跑死循环）：`termination_reason="cpu_limit"`，按 cgroup v2 `cpu.stat` 在 `[0.78s, 1.5s]` 内终止。
- **内存预算**（`memory_bytes=32 MiB` 分配 256 MiB）：内核 OOM kill，`oom_killed=True`，`termination_reason="memory_limit"`。
- **输出预算**（`output_bytes=1 MiB`, `max_single_file_bytes=512 KiB`）：宿主监控触发 `termination_reason="output_limit"`。

---

## 3. 小批实测数据（`lab/sandbox/bench_wp2.py`）

### 3.1 玩具求解器（anytime 协议 + 实时可见 + pause → confirm → snapshot → 黑盒裁判）
- 实例与规则：`spec/schema-v3/examples/cases/g11-none/{instance,rules}.json`；候选模板：`schedule.json`（目标值 `24`）。
- 实时观测时间线：
  - `t = 0.960 s`：宿主见到 1 个候选（`cand_0001.json`）
  - `t = 1.914 s`：宿主见到 2 个候选（`cand_0001..0002.json`）
  - `t = 2.867 s`：宿主见到 3 个候选（`cand_0001..0003.json`）
  - `t = 3.824 s`：宿主见到 4 个候选（`cand_0001..0004.json`）
- 截止冻结：`pause()` → `confirm_paused()` 耗时 **`30.857 ms`**（`basis="cgroup_freezer"`）；冻结时 4 个候选，冻结态等待 `1.2 s`（大于 `1.0 s` 提交周期）后仍为 **4 个候选**（零泄漏写入），且 `usage().wall_seconds` 固定在冻结时刻 `3.9242 s`（未随冻结期增长）。
- 快照与黑盒判定：`snapshot_id="snap-7e62babd58de4f52"` 捕获 4 个候选（自动排除 `.tmp` 与 `.` 开头文件）；经 `ding_m0_ref.judge()` 黑盒判定 **4/4 为 `valid`，`objective = 24`**。
- 实测资源：`cpu_seconds = 0.061236 s`，`memory_peak_bytes = 9,605,120`（~9.16 MiB），`wall_seconds = 3.9242 s`。

### 3.2 冻结延迟分布（30 次，容器内运行活跃 Python 进程）

| 指标 | 实测值（ms） |
|---|---|
| Trials | 30 |
| Min | `7.402` |
| **P50** | **`10.929`** |
| **P95** | **`20.624`** |
| P99 | `21.949` |
| **Max** | **`22.215`** |
| Mean ± Stdev | `12.926 ± 5.031` |

- **对 §9.1 `close_tolerance_ms` 的预登记建议**：
  - 单容器实测 30 次冻结最大值 `22.215 ms`（加上首次冷容器玩具求解器的 `30.857 ms`）。
  - 建议 M0 / 单机低并发下将 §9.1 的 `close_tolerance_ms` 预登记为 **`100 ms`**（约为实测最大值的 3.2×–4.5×）；待 WP8 支持多容器并发后，须在满并发负载下复测 30 次冻结延迟，如 P99 接近 50 ms 则在正式批预登记前上调至 `200 ms`。

### 3.3 CPU 计量精度（5.0 s 单核 busy-loop，3 次独立运行）

| Trial | 容器内 `time.process_time()` (s) | 宿主 cgroup v2 `cpu.stat` (s) | User / Sys (s) | 绝对差 (s) | 相对差 (%) | 宿主墙钟 (s) | 采样数 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | `5.000348` | `5.042371` | `5.034366 / 0.008005` | `+0.042023` | `+0.840%` | `5.1230` | 371 |
| 2 | `5.000273` | `5.039148` | `5.032860 / 0.006287` | `+0.038875` | `+0.777%` | `5.1273` | 355 |
| 3 | `5.000030` | `5.041479` | `5.033473 / 0.008006` | `+0.041449` | `+0.829%` | `5.1636` | 360 |

- **误差说明**：宿主 cgroup v2 `cpu.stat` 稳定高出脚本内 `time.process_time()` 约 **`+39 ms` ~ `+42 ms`（`+0.78%` ~ `+0.84%`）**。该正偏移是**结构性且符合口径的**——`cpu.stat` 计量的是整个容器 cgroup 的全部 CPU（含 Python 解释器启动、`import` 与进程退出清理），而脚本内部计时器在解释器启动后才开始。此外，通过 `stats?stream=false&one-shot=true` 直接从宿主读取 cgroup v2 计数器，单次采样耗时 ~2–6 ms 且不进入容器 cgroup，对求解器本身零 CPU 扰动。

---

## 4. 已知限制

1. **cgroup v2 `memory_stats.max_usage` 在 Docker Engine 29.6.2 `/stats` API 中为 `null`**：
   - 宿主侧无法通过 `/stats` 直接拿到内核 `memory.peak`，因此 `ResourceUsage.memory_peak_bytes` 取的是 25 ms 轮询周期内的 `max(memory_stats.usage)` 采样高水位（瞬时 <25 ms 的内存尖峰可能被低估）；但硬内存上限强制由内核 cgroup `memory.max`（且禁 swap）实时执行，OOM 判定通过 `State.OOMKilled` 精确捕获，不受采样间隔影响。
2. **`/output` 目录总额度为宿主侧监控 + 内核 `RLIMIT_FSIZE` 组合**：
   - Docker bind mount（macOS VirtioFS）不支持原生目录配额；单文件硬上限由内核 `ulimit fsize` 立即拦截（`EFBIG`/`SIGXFSZ`），总目录字节上限由宿主监控线程按 `25 ms` 周期强制终止。因此瞬时写入多文件时可能短暂超过 `output_bytes` 一个采样窗口（可通过调小 `max_single_file_bytes` 收紧）。
3. **macOS VirtioFS 绑定目录权限**：
   - 为使容器内 `UID=10001` 能向宿主 `/output` 原子落盘，`_prepare_output_dir` 将 `output_dir` 与 `output_dir/candidates` 设为 `0777`；调用方（WP8 Runner）应将每个 run 的父目录保持 `0700`（仅宿主当前用户可进入），以维持宿主侧多用户/跨 run 权限边界。
4. **自然退出后的最终 cgroup 采样窗口**：
   - 容器自然退出后 Docker `/stats` 返回 0，因此极短任务（<25 ms）的 `cpu_seconds` 可能仅取到启动后的有限样本；所有真实求解任务（≥数秒）及按预算 `pause()` / `kill()` 终止的任务均在冻结态读取精确 `cpu.stat`。

---

## 5. 建议的下一步

1. **WP8（Runner）接入**：直接调用 `lab.sandbox.launch(SandboxSpec(...))`，预算截止时按 `handle.pause() -> handle.confirm_paused() -> handle.snapshot(dest) -> handle.usage() -> handle.kill()` 编排，并将 `PauseConfirmation` 字段写入运行账本，按 `close_tolerance_ms = 100`（单并发）校验关闭窗口。
2. **WP12（BGA）沙箱联调**：用 `solver_bundle_dir=<solvers/bga>` 挂载到 `/solver`（只读），在 `sapper-lab-solver:v1` 内实跑 BGA 并经 `ding_m0_ref.judge` 黑盒验收。
3. **M1 并发压力复测**：在多容器并行（如 4–8 并发求解）下复测 30 次冻结延迟和 cgroup CPU 隔离度，为正式实验预登记最终 `close_tolerance_ms`。

---

## 6. WP2b 安全修复（Claude，验收时发现）
- **问题**：`/output` 是对不受信容器可写的宿主绑定目录。求解器可以把 `/output/candidates` 换成指向**宿主绝对路径**的符号链接（链接在宿主侧解析），原实现的 `is_dir()` / `iterdir()` / `copyfile()` 会跟随这个链接。实测：宿主哨兵文件 `{"secret":"HOST-SENTINEL-1234"}` 出现在了实时列表和冻结后的快照里，也就是说，不受信代码可以把宿主上任意 `.json` 读进受信侧。
- **修复**：宿主对 `/output` 的所有读取都改为基于 `O_DIRECTORY|O_NOFOLLOW` 打开的目录描述符；每个文件用 `O_NOFOLLOW` 相对目录描述符打开，`fstat` 确认 `S_ISREG` 后，从描述符读取内容。新增 `SandboxHandle.read_candidate(name, limit)` 安全读取接口。**Runner 实时捕获必须用它，不能自己去打开 Path。** `SnapshotResult` 新增 `rejected`：记录被拒的名字；`candidates` 本身不是真实目录时记为 `"candidates"`。
- **回归测试**（真实容器）：目录级链接 → 列表为空、快照为空、`"candidates"` 记入 rejected、宿主哨兵内容不出现在任何快照文件中；文件级链接 → 被拒，正常候选照常保留，`read_candidate` 对链接返回 None。沙箱测试套件 10/10 通过。
