# PI-P2 · pi 席位（docs/design/pi-seat.md §1、§3、§4）

作者：Claude（line P2，分支 `pi-seat`，已合入 `pi-gateway` 的 P1 提交 `642a5f1`、`09738c4`）。容器席位里的智能体从 lite 换成开源 pi 1.5.2，继续经受信网关调用 DeepSeek `deepseek-flash`。卡、验收、网关计量、隔离、holdout 与评测都不变。`run_seat_phase(..., harness="pi")` 可用，默认仍是 `"lite"`。

## 文件

| 文件 | 作用 |
|---|---|
| `ops/seat/pi/Dockerfile`、`package.json`、`package-lock.json` | 镜像 `sapper-lab-pi-seat:v1`：`node:22-bookworm-slim@sha256:be979e55…d6eb`（node v22.23.5）、python3（标准库）、ripgrep、fd-find；`npm ci --ignore-scripts --omit=dev` 按提交的 lockfile 安装 pi 1.5.2（123 个包全部来自 registry.npmjs.org，带 integrity），构建时校验 `pi --version` = 1.5.2；以 21001:22001（seat）运行；去掉 setuid/setgid 位。node_modules 不入库。 |
| `ops/seat/pi/build.py` | `python -B -m ops.seat.pi.build` 显式构建，输出 `BUILT <tag> <image id> <context digest>`；上下文恰好是 9 个文件，摘要写入镜像标签。`ensure_pi_image()` 仿照 `ensure_solver_image`（D-015）：只在 404 时构建，按 ID 引用时从不构建，构建串行；已存在但上下文摘要不符时报错，要求显式重建，绝不在运行中悄悄重建。 |
| `ops/seat/pi/launch.py`（镜像内 `seat-pi`） | 在 tmpfs 私有 HOME 写入 pi 配置与卡文件，记录 base 版本并替模型启动 base 运行，再在独立进程组中运行 pi，转发有界的 JSONL，到 cap 先 SIGTERM、3 s 后 SIGKILL，pi 退出后杀掉席位用户的其余所有进程。 |
| `ops/seat/pi/seat.py`（镜像内 `seat`） | 席位辅助命令（见下）。 |
| `ops/seat/pi/models.json`、`settings.json`、`instructions.md` | pi 配置与追加的系统提示（席位说明）。 |
| `ops/seat/pi/lab-client.sh`（镜像内 `lab`） | 调用挂载的单文件客户端 `lab/daemon/client.py` 的 `seat_main`。 |
| `ops/seat/pi/token_scan.py` | 受信扫描：在无网络的辅助容器中只读挂载两份席位凭据（和工作区），对数据计数并脱敏，只输出计数和脱敏后的数据。 |
| `ops/seat/pi/inspect_pi_container.py` | 在 pi 容器中由 node 自身探测：只能连到网关，外部地址、DNS、registry、pi.dev、上游均不可达；HOME 是私有 tmpfs，不在工作区内。 |
| `ops/seat/pi/fake_policy.py`、`fake_sse.py` | CI 用的确定性模型策略（P1 假上游 `--scenario tools --policy`），以及只测镜像时使用的本地 SSE 替身。 |
| `ops/seat/container_seat.py` | 新增参数 `harness="lite"|"pi"`、`pi_image`、`fake_policy`；抽出 `preflight()`；新增 `pi_session()`、`seat_kill_all()`、`token_scan()`。lite 路径的挂载、镜像、资源和命令都不变。 |
| `lab/mvp/seat_phase.py` | `run_seat_phase(..., harness="lite"|"pi", pi_cap_s=780, pi_fake_policy=…)`；`token_budget` 的上限与全局上限都取自 `lab.gateway.meter.GLOBAL_LIMIT`（D-016：5,000,000），不写死数字；运行时以网关报告中的 `global_limit` 为准。 |
| `lab/mvp/tests/test_pi_seat.py`、`test_pi_seat_docker.py`、`ci/check.sh` | 测试，以及 CI 的 MVP Docker 段（显式构建镜像后运行 pi Docker 测试）。 |

## 镜像

```sh
python -B -m ops.seat.pi.build
# BUILT sapper-lab-pi-seat:v1 sha256:2f3cc74e95af9223d629d99772e900c7b16e5339fdf9db63893cce078116de7e sha256:ad961ad0a5b95e8f50f2a798bd5d857b99e72084d2c5a690d0d3cb72a880f030
```

基础镜像固定为 `node@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb`。镜像 ID 与 pi 版本写入 evidence 和返回值。同一上下文摘要重建时，镜像 ID 可能变化（apt 包未固定版本，层缓存也可能被清掉），所以身份以 evidence 里的镜像 ID 为准。席位容器按 ID 创建，研究进行中即使 CI 重新打了标签，也不影响正在运行的阶段。

## pi 的命令行与配置

席位容器（只连内部网桥，`--read-only`，`--cap-drop ALL`，no-new-privileges，1 GiB 内存，1 CPU，pids 256，`/tmp` 与 `/home/seat` 为 tmpfs）中，`seat-pi` 执行：

```
pi --no-extensions --no-mcp --no-skills --no-context-files --no-prompt-templates --no-themes \
   --no-approve --no-session --offline --provider gateway --model deepseek-flash --thinking off \
   --tools read,edit,write,bash,grep,find,ls --print --mode json \
   --append-system-prompt /opt/pi-seat/instructions.md -- "<任务提示>"
```

- 工作目录为 `/work`。环境变量是显式白名单：`PI_CODING_AGENT_DIR=/home/seat/.pi/agent`、`PI_OFFLINE=1`、`PI_TELEMETRY=0`、`PI_SKIP_VERSION_CHECK=1`、`LAB_GATEWAY_TOKEN`（由 `seat-pi` 从 `/run/gateway.token` 读出）、`LAB_SEAT_*`、`SEAT_CARD`、`PYTHONPATH=/app`、`NO_PROXY=*`。umask 为 0027。
- `models.json`：provider `gateway`，`baseUrl` 取 `LAB_GATEWAY_URL`（`http://gateway:8000/v1`），`api: openai-completions`，`apiKey: "$LAB_GATEWAY_TOKEN"`；模型 `deepseek-flash`，`reasoning:false`，`contextWindow` 131072，`maxTokens` 8192，compat 按契约设置（`supportsDeveloperRole/Store/ReasoningEffort:false`、`maxTokensField:max_tokens`、`promptCacheKeyMode:disabled`），cost 全为 0。
- `settings.json`：默认 provider 与模型、`defaultThinkingLevel:off`、`defaultProjectTrust:never`、关闭安装遥测和分析、`cacheWarming:off`、`shellPath:/bin/bash`；compaction 在约 48K token 时触发（`reserveTokens` 83072，`keepRecentTokens` 20000）；关闭 pi 的重试（`retry.enabled:false`，provider 级 `maxRetries:0`）：每次重试都是一次新的网关接纳，上游 502 按整笔预留计费（每轮约 19–20K token），没有实测证明需要重试；HTTP 空闲超时 280 s（网关上游超时 240 s）；禁止图片。
- 配置、卡文件与状态都放在私有 HOME（tmpfs，0700），容器删除时一并消失，不会进入工作区快照。会话用 `--no-session`，不写会话文件。

**网络**：容器网络本身只连通网关。CI 的 evidence 另外由 node 证明：网关 `/health` 返回 200；pi.dev、registry.npmjs.org、api.deepseek.com、github.com、1.1.1.1 以及假上游的地址都连不上；DNS 一律失败。pi 的 grep 和 find 需要 rg 和 fd，镜像中已装好，因此 pi 不会尝试下载（离线模式本来也会跳过下载，但那样两个工具就不可用）。

## `seat` 辅助命令

卡坐标（task_id、cases、catalog、entry、params、seed、cpu/wall 秒数、会话开始时间、交付期限与 cap）从私有卡文件读取。状态（各工作区版本的运行和结果、冻结记录）保存在私有 HOME，并用 flock 加锁。

| 命令 | 行为 |
|---|---|
| `seat status` | 卡状态与 seq、`deliver_in_s` / `killed_in_s`、工作区版本、是否已修改、剩余 dev_runs、各版本（含 base）的目标值，以及 `next` |
| `seat cases` | 指定 case 及其实例摘要，附 base 目标值 |
| `seat run --all \| --case NAME` | 需要时自动 task.ack、task.start（用 task.show 的 seq；重试时找到带本键的事件，按原 seq 重放）。input.list 后对**当前**工作区版本发起 dev.run，键为 `pi-run-<版本>-<case>`：同一版本重放得到同一个运行，改动后必然是新运行 |
| `seat result [--wait]` | 轮询当前版本的结果（`--wait` 最多等 min(240, run 秒数+120) 秒，且不超过 cap 前 20 s），逐 case 给出 objective、base、delta 和 `all_valid` |
| `seat freeze` | 当前版本必须在每个 case 上都已运行、已结束且 valid，否则拒绝（`verify_first`、`results_pending`、`invalid_cases`）。键为 `pi-freeze-<版本>-<n>`，每次冻结都是新键；超时重试沿用原键 |
| `seat done` | 未冻结时拒绝（`freeze_first`），冻结后改过代码时拒绝（`workspace_changed_since_freeze`）；键为 `pi-done`，seq 取自 task.show |

输出是一行 JSON：`{"ok":true,…}` 或 `{"ok":false,"error":码,"message":…}`。退出码 0 表示成功，1 表示拒绝，2 表示客户端错误。守护进程的拒绝码和消息原样转出。每次输出都附 `deliver_in_s`，剩余不到 150 s 时另附 `hurry`，提示立即冻结并交付。工作区遍历与守护进程快照规则相同（跳过点文件和 `__pycache__`，拒绝链接、设备和多链接文件），测试确认它与 lite 和 `bundle_digest` 的摘要逐字节一致。

## 席位说明与任务提示

`instructions.md`（追加的系统提示，约 3.3 KB）：
- 目标是改进 `solvers/bga/` 下的代码，entry、参数、seed 和预算固定；
- 介绍 `seat` 各命令；
- 600 s 内交付，780 s 被杀；
- invalid 会阻止冻结；
- 工作步骤：grep 或 read 相关片段，及早做一次小改动，`seat run --all`，`seat result --wait`，与 base 比较，短暂迭代，然后冻结并交付；
- 边界：只改 `solvers/bga/`，临时文件放 `/tmp`，不开后台进程，不读凭据，不联网。

任务提示由 `seat_phase.task_prompt` 生成，内容包括卡 ID、卡的 goal、case、固定参数和"base 已替你启动"，并重申上述步骤。

## `run_seat_phase(harness="pi")`

与 lite 共用：同一张卡、同一套 operator prepare/review/accept、`_check_artifact`、返回形状和重跑规则（result.json 复核后重载；real 中断不自动重跑）。pi 路径的差异如下：

1. `ensure_pi_image()` 取镜像 ID（不会隐式重建）；
2. `preflight()` 完成隔离证明，其中包括 pi 探测；
3. `cap = min(780, 900 − 自席位登记以来的秒数 − 60)`，因为网关令牌在登记时的 15 分钟租期结束时到期（D-014）；
4. `pi_session()`：宿主同样在 cap+30 s 时切断；无论 pi 如何结束，之后都以席位用户执行 `kill(-1)`，模型即使杀掉 launcher 也活不过 cap；
5. 等网关不再有在途预留后读取计量（cap 切断时可能还有一个请求在途）；
6. 受信辅助容器对 pi 的输出流和 stderr 计数并脱敏，并扫描整个工作区，工作区中出现凭据即判失败；脱敏后的流（≤ 16 MiB）写入 `pi-events.jsonl`（0600），evidence 中保存有界摘要（事件、各轮 usage、工具调用、launcher 记录、最终文本）；
7. 是否进入审核**以卡状态为准**：最后一个事件是 delivered 才 review 和 accept；
8. 对验收的文件、evidence.json 和 pi-events.jsonl 再扫一遍凭据，命中即判失败。

evidence 和返回值记录 `harness`、`pi.version`、`pi.image`、`pi.cap_s`。卡预算：tokens 取调用方传入的 `token_budget`（编排在 fake 和 real 中都传 1,500,000）；`max_turns` 在 real 中为 150，fake 中为 40；dev_runs 为 5 × case 数。

## 测试

- `lab/mvp/tests/test_pi_seat.py`（20 项，无 Docker）：
  - `seat` 对着假守护进程：摘要一致；完整路径与请求键；各种拒绝；冻结后改动必须重冻且换新键；transition 重放原 seq；守护进程拒绝与客户端错误；等待受 cap 约束并带 hurry；
  - launcher：pi 命令行；配置只写进 HOME，令牌只以变量名出现；转发有界；cap 杀掉整个进程组；`kill(-1)` 只在席位 UID 下执行；
  - lockfile、Dockerfile 摘要、说明文字、harness 与预算参数校验、假策略、摘要有界。
- `lab/mvp/tests/test_pi_seat_docker.py`（9 项，`MVP_SEAT_DOCKER=1`）：
  - `PiImage`：镜像标签、用户和工具；在无网容器中用真实 pi 对接本地替身跑 `sleep 600`，cap 15 s，退出码 124，之后容器里不剩任何进程；
  - `FakePiSeatPhase`：真实 pi、真实网关和脚本化工具调用依次完成 grep → read → 越界写（失败）→ edit → 打印两份凭据 → `seat run --all` → `seat result --wait` → `seat freeze` → `seat done`；验收的 artifact 等于冻结 bundle，与 base 不同，只改了 bga.py；网络与挂载隔离成立；输出流中两份凭据都被脱敏，工作区、artifact、evidence 中均为 0；pi 的逐轮 usage 与网关计量逐条一致（9 行）；重跑时重载；
  - `PiCapSeatPhase`：模型停滞，cap 设为 30 s：退出码 124，状态 `cap`，卡停在 in_progress，未交付。
- 本地单独运行：20 项 OK（含 pi 的 stdin 为空、重试关闭、全局上限取自网关常量）；Docker 9 项 OK（约 77 s）。

## 全量 CI

`PY=… ci/check.sh`（合入 `09738c4` 后的 `563aa2a`）：**全绿**，`ci: OK (251 frozen files)`。其中 lab/mvp/tests 64 项（单元测试，Docker 部分跳过），MVP seat + e2e（Docker）13 项，pi seat（Docker）9 项，lab/runner/tests 61 项。此前有一轮在 `lab/runner/tests/test_cold_gate.py::test_adopt_prepared_lease_do_not_execute_early_or_twice` 失败：主机负载约 12，用 2 s 等待求解器启动。本分支没有改动 lab/runner，同一测试在 `pi-gateway` 工作树中连跑 3 次都通过，在本分支单独连跑，4 次中 3 次通过。这属于 P1 所说的 runner 负载抖动，重跑后通过。

## 偏差（均已采用最接近的稳妥做法）

1. pi 参数比契约多了 `--no-approve`、`--no-themes`、`--offline`、`--provider gateway --model deepseek-flash --thinking off` 和 `--no-session`：不加载工作区里 `.pi/` 的任何项目配置，也不写会话文件。
2. 启动 pi 前，harness 先 `seat init` 记录 base 版本，再用 `seat run --all` 跑一次 base（占 15 个 dev_runs 中的 3 个），模型因此可以直接与 base 比较，不必在 600 s 内自己先跑 base。这一步是 harness 而非模型发起的 D3 调用，记录在 evidence 的 `harness.base_run`。
3. 镜像装了 ripgrep 和 fd-find：没有它们 pi 的 grep/find 不可用。apt 包没有固定版本，只固定了 node 基础镜像摘要和 npm lockfile。
4. pi 容器的资源为内存 1 GiB、pids 256、`/tmp` 256 MiB，另加 `/home/seat` tmpfs；lite 不变（256 MiB、96）。
5. `lab` 客户端仍像 lite 一样从仓库只读挂载，没有烤进镜像；`seat`、launcher 和配置在镜像内。
6. compaction 阈值约为 48K token，没有贴近 131072，目的是限制每轮重发的上下文和 token 消耗（网关请求上限已由 P1 提到 1 MiB）。
7. usage 一致性：fake 模式要求 pi 的逐轮 usage 与网关计量逐条相等；real 模式只记录 `usage_agreement`，因为 cap 切断后可能有一条 pi 没看到的计量行，pi 也可能重试或做 compaction。计量侧的硬检查（轮数、卡和全局上限、全部已报告、无在途预留）在两种模式下都执行。
8. 交付后网关以 403 `inactive_seat_or_card` 拒绝下一次请求，pi 随即结束。这是 pi 的正常停止方式，不计为错误（fake 中有 10 轮，计量 9 行）。
9. lite 的返回值和 evidence 新增 `"harness": "lite"`，只是增加字段。
10. 凭据对模型可见：`models.json` 契约要求 `$LAB_GATEWAY_TOKEN`，席位令牌文件也必须能被同一 UID 读取，因此 bash 能读到它们。这本身不越权：网关和守护进程照常计量、照常授权。防线是受信容器脱敏，以及对工作区、artifact 和 evidence 的扫描；只能识别原样出现的令牌，编码后的形式识别不了。

## P1 转来的四项
1. `token_budget` 上限与全局上限：改为导入 `lab.gateway.meter.GLOBAL_LIMIT`，有测试确认是同一个常量（5,000,000）。
2. pi 的 stdin：launcher 以 `stdin=/dev/null` 启动 pi（`seat` 子进程也一样），有测试确认子进程读到空的 stdin。
3. 重试：`settings.json` 中 `retry.enabled:false`，provider 级 `maxRetries:0`，有测试确认。
4. 假上游工具模式：`container_seat` 以 `--scenario tools --policy ops.seat.pi.fake_policy:respond`（cap 测试用 `:stall`）启动假上游。

## 给 P1 / 编排的说明
- P1 的 `--scenario tools --policy` 正好够用，无需更多改动。
- 编排以 `harness=` 调用即可；`pi_cap_s` 和 `pi_fake_policy` 只供测试，real 模式拒绝非默认策略。

## 真实运行的风险
- **780 s 是主要约束**：真实参数下每次 dev.run 限 60 s，`seat result --wait` 最长等 180 s。base 运行已提前启动，实际能做 1 到 3 轮"修改、运行、比较"。`--print` 模式无法在会话中途插话，只能靠 `seat` 每次输出中的 `deliver_in_s`，以及剩余不到 150 s 时的 `hurry` 提示。到点被杀就不算交付：`accepted=False`，正常写出 result.json。
- **token 预算**：pi 每轮都重发完整上下文。fake 中系统提示加 7 个工具 schema 约 3K token，真实上下文会随读文件增长，到 compaction 阈值时每轮约 50K。1,500,000 大约够 30 轮满上下文，一般够 60 到 150 轮。实际多半先撞上 780 s。网关预留按字节计算，还要加上 8192 的 max_tokens，因此接近上限时，即使账面还有余额，大请求也会被拒。compaction 自身也要调用一次模型，计入 150 轮。
- **令牌窗口**：cap 从席位登记时刻倒推，提前 60 s 结束。从登记到 pi 启动之间的步骤（对照检查、隔离探测，其中 node 探测约 30 s，以及 base 运行）约 1 分钟，cap 仍能达到 780 s。
- 模型可以绕过 `seat`，直接用 `lab freeze` 冻结未验证的代码；这时 operator review 会抛异常，real 根目录停在 started 状态，需要人工处理（与 lite 相同）。
- 模型可能在 `/work` 里留下临时文件：说明已要求放到 `/tmp`；点文件不进快照。
- pi 重试已关闭：上游一次瞬时错误（502 等）就会结束会话，本次运行不交付。这是为了不重复计费而有意接受的取舍；若真实运行显示需要重试，再按实测打开。
- 真实 DeepSeek 的工具调用细节（参数 JSON 的质量、finish_reason 等）只在 P1 的 fixture 上验证过，第一次真实运行时要查看 `pi-events.jsonl`。
