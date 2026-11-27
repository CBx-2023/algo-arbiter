# MVP-A · 席位修改求解器代码（MVP.md §4A）

`lab/mvp/seat_phase.py: run_seat_phase(root, *, real, linux_deps, dev_cases, token_budget=200_000)` 一次完成 MVP §1 第 2–3 步：在全新的 D3 权威上签发 `freeze_receipt` 卡，容器席位（lab-lite-agent `--code`）读 BGA 源码、写入修改、`dev.run`、读 `dev.result`、冻结、`task.done`；操作员用生产 Referee 机检之后签发验收卡，独立审计员 `deliverable.read` 并 `task.accept`。返回的 `artifact.files` 取自审计员读到的 base64 文件映射，并校验它重算出的 bundle 摘要等于冻结回执中的 artifact。fake 与 real 走同一条代码路径，只有网关背后的上游不同。

## 组成

| 部分 | 文件 | 说明 |
|---|---|---|
| 写文件工具 | `lab/agents/lite/tools.py` | `write_workspace`：从工作区根逐级 `O_NOFOLLOW\|O_DIRECTORY` 打开父目录（父目录须已存在），路径组件不得以点开头、不得为 `__pycache__`、不得含分隔符；已存在的目标必须是单链接普通文件；内容先写入同目录的点号临时文件（快照不收录），fsync 后 rename 覆盖，因此即使目标被并发换成链接，也只会被替换、不会被跟随。单文件 ≤ 64 KiB，每卡（每个 agent 进程）累计 ≤ 1 MiB，新文件模式 0640（守护进程经席位专组读取）。`edit` 要求旧文本恰好出现一次，结果仍受同样的上限约束。另有 `list`、`search` 和按行窗口的 `read`（每次 12 KiB），都只读普通单链接文件。 |
| 代码模式状态机 | 同上 `SeatTools(writable=True)` | 运行与结果按**工作区版本**记账。版本号就是 lab/runner-bundle@1 摘要，与守护进程快照算出的摘要逐字节一致（有测试）。`dev.run`、`freeze` 的请求键绑定版本摘要：崩溃后重放取回同一回执，改过代码必然是新运行。只有当前版本的每个指定 case 都 valid 时才提供 freeze；冻结后再改代码，`task.done` 拒绝（`workspace_changed_since_freeze`）。`current.evidence` 保留各版本（含未修改的 base）的目标值，供模型比较。 |
| agent 循环 | `lab/agents/lite/agent.py` | `--code` 使用代码卡提示词、`max_tokens=6000`、有界历史（最近一条结果完整保留，更早的截短到 400 字节）、模型自写 note（最多 6 条）、`tokens_left`/`turns_left`，以及接近预算或时间上限时指向 freeze/task.done 的提示（只提示，不代替模型行动）。保留原有的轮次和 token 上限、回执与当前状态分离、请求键重放。M1-10a 试点表面（只读工具、逐 case 动作、700 token）不变，原测试和回放证据均不改。 |
| 假上游 | `ops/seat/fake_model.py --scenario code` | 先尝试写 `../outside.py`（须被拒为 `invalid_path`），再 search → read `solvers/bga/bga.py`，用**实际读到的行**构造 edit：把选择步骤的二元锦标赛换成三元锦标赛（选择压力变化，调度仍然合法），随后 dev.run（全部 case）→ dev.result → freeze → task.done。 |
| 容器 | `ops/seat/container_seat.py`、`check_container_peers.py` | 参数化席位 ID、种子文件（恰好 6 个 BGA 文件，与 `BGA_BUNDLE_FILES` 一致；原先的 glob 会带上 `bench_small.py`）、挂载的 dev 目录、假上游场景、agent 额外参数与超时。默认值仍复现 M1-10a。 |
| 操作员 | `ops/seat/mvp_operator.py` | prepare（登记 PI、算法席位、审计员、同角色对照席位，签发工作卡与对照卡）、review（逐个核对冻结 bundle 上每个指定 case 恰好一份 valid 的签名判定，并签发验收卡）、accept（以审计员 UID、socket、凭据 ack → deliverable.read → task.accept）、history。 |

dev 实例：卡的输入是 generator v1 dev 目录（`sha256:53b958d5…`），守护进程按 `ding-m0-per-unit-at-batch-none` 规则解析，与 holdout 的 `pilot_plan()` 同族。默认 case 为 `n6_m3_L1/s0`、`n6_m6_L2/s0`、`n6_m10_L5/s0`，即 holdout 分层中每个 m 各取一个 n=6 的实例，L 依次增大。参数：fake 用 pop 10 / iter 10，每次运行 20 s；real 用 pop 40 / iter 100，每次运行 60 s（宿主上 n6_m10_L5 约 7 s）。dev_runs = 5 × case 数。

## 返回值（fake，CI 中的一次实跑）

```python
{"freeze": {"task_id": "MVP-ci-study-…-seat", "revision": 1, "attempt": 1, "card": "sha256:…",
            "kind": "freeze_receipt", "artifact": "sha256:9b306acf…", "checks": "sha256:…",
            "receipt": "sha256:a30a7bd2…", "machine_checks": "missing"},
 "accepted": True,
 "artifact": {"files": {"solvers/bga/bga.py": b"…", …6 files}, "entry": ["python3","-B","-m","solvers.bga","--mode","oneshot"],
              "params": {"pop_size": 10, "max_iter": 10, "decoder": "faithful"}, "bundle": "sha256:9b306acf…"},
 "base_digest": "sha256:b9622929…",
 "usage": {"turns": 10, "input_tokens": 16369, "output_tokens": 288},
 "events": [{"task_id", "attempt", "seq", "from", "to", "actor"}, …],   # 工作卡 issued→…→accepted 与验收卡
 "task_id": "…", "stop": {"status": "delivered", "turns": 10, "errors": 1},
 "dev_results": [{"case": "n6_m3_L1/s0", "objective": 751, "verdict_digest": …}, …],
 "changed_files": ["solvers/bga/bga.py"]}
```

`root` 中保存 `result.json`（返回值，文件为 base64）、`evidence.json`（逐轮 trace、网关计量、隔离证明、密钥扫描、事件链、审计结果）和 `seat-l0.tar`（D3 L0 及各 dev-run Referee 账本的只读导出）。fake 用的计量是“字节数/4”的估算值。

## 与 MVP.md 的偏差

1. **D3 L0 不直接放在 `root` 下。** 现有容器方案把 L0 放在 Docker 卷里：守护进程会检查属主和模式，DockerBackend 给求解容器绑定的又是 VM 内的路径；在 Docker Desktop 上把宿主目录绑进去，会改变属主语义。所以 L0 仍放在卷里，结束时导出为 `root/seat-l0.tar`。real 模式保留卷 `sapper-lab-mvp-<tag>-<hash>-l0`；fake 模式的卷随运行删除。
2. **"小 dev 目录"用的是整份 v1/dev 目录，只指派 3 个 case。** 守护进程的允许名单（`lab/daemon/catalogs.py`，不属于 A 线）只有 tiny-v1.1 和 generator v1 dev。D3 的覆盖率按整份目录计算，因此冻结回执的 `machine_checks` 汇总为 `missing`（M1-10a 也是这样）。操作员机检另行强制：每个指定 case 在冻结 bundle 上恰好一份经签名验证的 valid 判定。如果希望汇总为 `passed`，需要在守护进程允许名单中加入一个子集目录。
3. **1 MiB 写入总量按 agent 进程计。** 一张卡只运行一个进程，崩溃重启会重新计数，此时仍由卡的轮次和 token 硬上限兜底。写工具不能新建目录，也不能删除文件。
4. **重入。** 已有 `result.json` 时重新读取并复核（文件须重算出冻结摘要，仓库 BGA 须仍等于 base），不启动容器。fake 中途中断时从头重跑。real 中途中断时报错并给出卷名，不自动重跑，因为可能已经花费 token，重派按 D3 §8 由负责人决定。
5. `artifact.entry` 按 PROTOCOL.md 带 `--mode oneshot`。编排器用研究固定的入口和参数评测，不使用这个字段。

## 测试

- `lab/agents/lite/tests/test_write_tool.py`，15 项，CI 第 5 步自动发现：路径穿越、绝对路径、点文件、`__pycache__`、缺失的父目录；席位预置的符号链接（目标、目录组件、悬空链接、工作区根本身）和硬链接；FIFO 与目录；64 KiB 和 1 MiB 上限、文件模式 0640、不留临时文件；edit 的唯一匹配；试点表面仍只读；按行读取、search；本地摘要等于守护进程快照摘要；宽松 JSON 解析；代码循环端到端（假模型）、改代码后旧证据失效、冻结后改代码时 done 被拒、收尾提示。
- `lab/mvp/tests/test_seat_phase.py`，10 项：6 项离线（ID 符合 D3 模式、goal ≤ 500、默认 case 与 holdout 同规则族、base 摘要、real 中断不重跑、结果复核防篡改）；4 项 Docker 端到端（`MVP_SEAT_DOCKER=1`，由 `ci/check.sh` 的新增块运行，同时回归 M1-10a 的 `test_docker_pilot`）。端到端断言：已接受；返回文件重算出冻结 bundle 且不同于 base；只有 bga.py 改动；三个 case 的签名判定都 valid；容器内越界写被拒；轮次和 token 与网关账本逐项一致；密钥扫描通过；重跑直接返回同一结果。

## 真实运行前的风险

1. **网关令牌约 15 分钟后失效。** `lab/gateway/meter.py` 的授权按签发时 D3 凭据的租期（`TOKEN_TTL_MS` = 15 min）设到期时间，之后 D3 侧的续期不会延长它。从 prepare 起超过约 15 分钟，网关返回 401，agent 以 `gateway_http_401` 停止，席位没有交付。缓解：agent 在第 540 s 起提示模型立刻冻结。M1-10a 的 8 轮用时远短于这个窗口，但代码卡可能要 30–60 轮。根本修复属于 lab/gateway（续签或换发授权），建议负责人在 real 运行前决定。
2. **token。** 网关每轮按“提示字节 + max_tokens(6000) + 1024”预留，所以 200k 中最后约 25–40k 实际用不上；`tokens_left < 60k` 时提示收尾。读 12 KiB 窗口约 3–4k token，整轮提示估计 2–8k token。
3. 真实模型可能产出非法 JSON（代码需要转义），也可能改坏代码。前者每次耗一轮；后者在 dev.result 中可见，freeze 会被拦住；模型可以把代码改回去，因为 base 的结果保留在 evidence 中。MVP 不要求候选更好。
4. 每个 root 使用新的席位 ID（`seat-mvp-<hash>`），M1-10a 的 `seat-lite-1` 历史不占本次席位预算；但全局 1,000,000 的上限是共享的。real 开始前会检查全局账本中没有本席位或本卡的旧记录。
5. real 尚未执行（按要求）。它需要 `~/.sapper-lab/secrets/deepseek.key`，`container_seat` 只检查该文件的属主和模式，以只读单文件绑定的方式交给网关。
