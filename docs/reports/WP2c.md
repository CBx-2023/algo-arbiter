# WP2c Report — 并发冻结延迟与零泄漏复测（并发 1 / 4 / 8）

- **Branch / Worktree**: `wp2c-concurrency` (`/Users/hihi/Projects/Search/sapper-lab-wt/wp2c-concurrency`，基于 `main` `ed1c183`，含 WP2b `O_NOFOLLOW` 修复)
- **Owned Paths**: `lab/sandbox/bench_concurrency.py`、`docs/reports/WP2c.md`（未改动 `lab/sandbox/` 下任何已有文件）
- **Host / Docker Environment**: macOS Docker Desktop 29.6.2（`linux/arm64` / `aarch64`, 18 vCPU, ~8 GB RAM, cgroup v2），镜像 `sapper-lab-solver:v1`（`sha256:9c5875fdf3af047b214e3b933c270abc427f71766fea6d8fa93a3cdea50eaed5`）
- **Python**: `/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python`（纯标准库，未新增依赖）

---

## 1. 实验设计（`lab/sandbox/bench_concurrency.py`）

- **主实验（并发 `C ∈ {1, 4, 8}`，各 30 次独立试验，共 90 次冻结）**：
  - 在并发级别 `C` 下，预先常驻启动 `C - 1` 个背景容器（每容器 `cpus=1.0, memory_bytes=128 MiB`），持续执行无休眠 100% CPU 整数忙循环，全程保持运行（试验前后核对容器 `running=True` 且记录 cgroup CPU 利用率）。
  - 每次试验启动 1 个全新目标容器（`cpus=1.0, memory_bytes=128 MiB`），执行无休眠 100% CPU 忙循环并**每 `25 ms` 原子写入一个候选文件**（`.tmp -> flush -> os.replace` 到 `/output/candidates/cand_NNNNN.json`）；热身至少产生 ≥2 个候选且满 `150 ms` 后，由宿主发起 `handle.pause() -> handle.confirm_paused(timeout_s=5.0)` 计时。
  - **冻结期零泄漏校验**：确认 `cgroup_freezer` 冻结后，在冻结态继续等待 **`250 ms`**（约为写入周期的 `10×`），比对冻结前后 `list_live_candidates()` 文件名列表是否完全一致，并调用 WP2b 的 `O_NOFOLLOW` `handle.snapshot()` 核验候选数与 `snap.rejected == []`。
- **补充诊断（8 并发同刻齐停突发，`10` 轮 × `8` 容器 = `80` 次冻结）**：
  - 模拟 WP8 批量任务同时撞到同一墙钟截止时刻的极端情况：8 个运行相同忙循环+25ms 写入负载的容器在 `threading.Barrier(8)` 上同时发起 `pause() -> confirm_paused()`，观察 Docker daemon / containerd 并发冻结排队尾延迟与零泄漏表现。

---

## 2. 验证命令与退出码

在 `/Users/hihi/Projects/Search/sapper-lab-wt/wp2c-concurrency` 执行：

| # | 命令 | 退出码 | 结果摘要 |
|---|---|---:|---|
| 1 | `/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python lab/sandbox/bench_concurrency.py` | `0` | 总墙钟 `92.021 s`；主实验 90/90 零泄漏、突发诊断 80/80 零泄漏；收尾自检残留容器 `0`、残留暂存目录 `0` |
| 2 | `PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python ci/check.sh` | `0` | `ci: OK (251 frozen files)` + WP2 现有 10/10 套件全部通过 |

---

## 3. 实测数据

### 3.1 主实验：单目标冻结 vs 背景 CPU 满载容器（每档 30 次）

| 并发数 `C` | 背景忙容器数 | 背景容器均 CPU 利用率 | Trials | Min (ms) | **P50 (ms)** | **P95 (ms)** | **P99 (ms)** | **Max (ms)** | Mean ± Stdev (ms) | 冻结前最少候选数 | 冻结期泄漏（试验数 / 文件数） | `snapshot.rejected` |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **1** | 0 | — | 30 | `6.517` | **`18.878`** | **`21.526`** | **`25.443`** | **`26.707`** | `16.184 ± 5.395` | 7 | **`0 / 0`** | 0 |
| **4** | 3 | `1.001` | 30 | `9.330` | **`19.885`** | **`22.252`** | **`27.974`** | **`30.258`** | `17.367 ± 5.490` | 7 | **`0 / 0`** | 0 |
| **8** | 7 | `1.002` | 30 | `10.273` | **`20.371`** | **`24.716`** | **`30.635`** | **`32.285`** | `18.584 ± 5.291` | 7 | **`0 / 0`** | 0 |

观察要点：
1. **背景负载真实满载**：`C=4` 与 `C=8` 的背景容器 cgroup CPU 利用率均为 **`1.001`–`1.002` vCPU/容器**，全部持续运行至该档结束未掉线。
2. **错峰并发扩展平缓**：从 `C=1` 到 `C=8`（8/18 vCPU 满载），冻结延迟中位数仅上升 `+1.49 ms`（`18.88 → 20.37 ms`），P95 上升 `+3.19 ms`（`21.53 → 24.72 ms`），最大值上升 `+5.58 ms`（`26.71 → 32.29 ms`）。
3. **100% 零泄漏**：目标容器在每 `25 ms` 持续原子写候选的压力下，全部 **90/90 次试验在 `250 ms` 冻结保持窗口内新增文件数为 0**，WP2b `O_NOFOLLOW` `snapshot()` 零拒绝、计数精确一致。

### 3.2 补充诊断：8 容器同刻齐停（`Barrier(8)` × 10 轮 = 80 次冻结）

| 口径 | 样本数 | Min (ms) | **P50 (ms)** | **P95 (ms)** | **P99 (ms)** | **Max (ms)** | Mean ± Stdev (ms) | 泄漏文件数 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 单容器冻结延迟 | 80 | `11.695` | **`27.269`** | **`63.779`** | **`64.926`** | **`65.902`** | `29.955 ± 13.088` | **`0`** |
| 每轮 8 容器最慢者（worst-in-burst） | 10 | `25.589` | **`29.491`** | **`52.553`** | **`63.232`** | **`65.902`** | `33.545 ± 12.013` | **`0`** |

关键发现：虽然单个容器在 7 个满载背景下冻结的最大延迟仅 `32.29 ms`，但当 **8 个容器在同一毫秒集中调用 `docker pause`** 时，Docker daemon / containerd 锁竞争会把尾延迟拉高约 2 倍（**`P95 = 63.78 ms`，`Max = 65.90 ms`**），**已超过单并发的 `50 ms` 阈值**。

---

## 4. 对 M0 / 正式批 `close_tolerance_ms` 与并发上限的建议

| 运行模式 | 推荐并发上限 | 推荐 `close_tolerance_ms` | 实测依据与安全余量 |
|---|---:|---:|---|
| **M0 单并发 / 低并发错峰** | `C ≤ 4`（错峰启动/截止） | **`50 ms`** | `C=1` Max `26.71 ms`、`C=4` Max `30.26 ms`（余量 `1.65×–1.87×`），与 A3 预登记口径完全一致。 |
| **M1 常规多并发（推荐默认）** | **`C ≤ 8`**（错峰，或允许同刻齐停） | **`100 ms`** | 覆盖 `C=8` 错峰 Max `32.29 ms`（`3.1×`）**及** 8 容器同刻齐停 Max `65.90 ms`（`1.52×`），避免同秒批量任务齐停触发假超时；如果 Runner 侧保证不同 worker 截止时间至少错开 `50 ms`，可收紧至 `75 ms`。 |
| **高并发 `C > 8`** | 暂不建议 | 需另行复测 | 本机 Docker Desktop VM 内存上限仅 `~8 GB`；超过 8 并发时内存压力与 daemon 并发队列延迟尚未测绘。 |

---

## 5. 沙箱代码评估与收尾核验

- **是否需要修改 `lab/sandbox/` 已有代码**：**不需要**。main 上的 `lab/sandbox/`（含 WP2b 修复）在 1/4/8 并发（共 170 次真实容器冻结）下表现稳定、零泄漏、零误拒。
  - **可选的后续小优化建议**（非阻塞，留作 M1 讨论）：`confirm_paused()` 当前轮询间隔 `2 ms` 并经 `/containers/{id}/json` 同步二次检查；在极端 8 路同刻齐停场景下，若 Runner 层将多 worker 启动错峰 ≥`50 ms`，即可把齐停尾延迟从 `~65 ms` 压回 `~30 ms`。
- **收尾洁净核验**（脚本内置检查 + 宿主 shell 独立复核）：
  - `remaining_managed_containers = 0`（`docker ps -a --filter label=sapper_lab.managed=true` 为空）；
  - `remaining_staging_dirs = []`（`$TMPDIR/sapper-sandbox-in-*` 为空）；
  - `remaining_bench_dirs = []`（`$TMPDIR/wp2c-*` 为空）。
