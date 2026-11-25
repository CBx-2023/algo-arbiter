# R16 · M0 独立验收报告（agy）

- **评审基线**：`main` `1261ffc`（未修改任何生产代码与冻结基线 `spec/`）。
- **独立性边界**：agy 未参与 WP1（账本）、WP8/8b/8c/8d（Runner）、WP9/9b/9c（裁判）与 WP10/10b（CLI / 图投影 / M0 验收脚本）的实现。
- **利益回避声明**：**WP2（`lab/sandbox` 沙箱）由 agy 实现，C6 中依赖沙箱隔离机制的部分（容器只读挂载、无网、非 root、无 Docker socket、防符号链接读取等）在此明确回避，交由 Codex 独立复核。** 本报告对 C6 仅审阅 WP10b 验收脚本逻辑、门禁行为与非沙箱 CLI 默认行为。
- **对抗测试套件**：[conformance/review-m0/test_m0_adversarial.py](../../conformance/review-m0/test_m0_adversarial.py)（沿用 `conformance/review-wp9/` 惯例：**红灯 = 未修复的契约反例/缺陷**，绿灯 = 对抗下成立）。

---

## 0. 结论摘要

**当前结论：暂不能签字 M0（NO SIGN-OFF）。**

核心原因：
1. **全新克隆仅按文档无法跑通**：按 `README.md`、`docs/reports/WP10.md` 与 `bin/lab --help` 操作，默认环境 `0/7 FAIL`，仅按 `README.md` 装 `jsonschema` 时仅 `1/7 PASS`，未初始化 `deps/sapper` 子模块时 C7 失败（且 `README.md` 仍明确写“M0 不依赖 sapper”）。在补齐未写明的前置条件后，实测 `7/7 PASS`（约 15.4 s）。
2. **`lab/m0/acceptance.py` 存在空成立与证明不足**：C4 存在 `n_acc == 0` 空成立且漏检 `within_tolerance` / `Docker` 恢复；C3 未构造伪造 `claimed_objective` 或多合法解，无法真正证明“裁判重算”；`bin/lab m0 accept --no-docker` 跳过必选条件 C6 却返回 `"passed": true` 与 `exit 0`；C7 仅检查 `"lab.objective" not in data`。
3. **仅通过公开 CLI 与公开 API 构造出 7 个最小可复现反例**（对抗套件 15 项测试：**8 PASS / 7 FAIL**），涵盖：C7 成绩泄露与伪造创建者、C7 双 L0 并发重复写 note、C4 混合后端 `lab run recover` 互相阻塞、C4 未锁定 `Referee(signer=...)` 导致 attempt 永久不可选取、`lab ledger verify` 在缺失目录静默建空账本退出 `0`、`m0 accept --no-docker` 跳过 C6 仍报 `passed: true`、以及同秒重建图导致 `note-published` 审计记录滞后。

详见 §4 的 6 项**阻塞签字（Must-Fix）**清单；6 项修复并通过复验（且 Codex 完成 C6 沙箱隔离复核）后即可签字。

---

## 1. 全新克隆按文档跑 `bin/lab m0 accept`（新人视角实测）

从 `main`（`1261ffc`）全新 `git clone` 到临时目录，分别按 4 种条件实测 `./bin/lab m0 accept`：

| 场景 | 执行条件 | 退出码 | 结果 | 失败根因 |
|---|---|---:|---|---|
| **1. 默认环境**（初始化子模块后直接运行 `./bin/lab m0 accept`） | 不设 `PY=` | `1` | **0/7 PASS**（C1–C7 全 FAIL） | `bin/lab` 在无 `.venv` 时回退到系统 `/usr/bin/python3`（3.9.6），缺少 `jsonschema`；`README.md`、`WP10.md`、`bin/lab --help` 均未说明如何给 `bin/lab` 传 `PY=`，也未写明需 Python ≥ 3.10。 |
| **2. 严格按 `README.md` 准备环境**（Python 3.12 + 仅装 `jsonschema`，已初始化子模块） | `PY=<only-jsonschema-venv>` | `1` | **1/7 PASS**（仅 C2 PASS；C1/C3/C4/C5/C6/C7 FAIL） | ① C1 校验 `tiny-v1.1` 需要 `ortools`（`conformance/cpsat/requirements.txt`）；② C3–C6 需要 `psutil`（`lab/runner/requirements.txt`）；③ C7 因 C4 失败级联失败。`README.md` 只写“需要一个装有 `jsonschema` 的 Python”，未列出 `psutil` 与 `ortools`。 |
| **3. 仅按 `README.md` 不初始化子模块**（使用完整 venv） | 完整 `PY=`，未跑 `git submodule update --init` | `1` | **6/7 PASS**（C7 FAIL） | `FileNotFoundError: .../deps/sapper/lib/sapper.py`。`README.md` L19 仍写 `deps/sapper.lock.json`“尚未接入”，L28 仍写“M0、M1 不依赖它”，且 `WP10.md` 与 `bin/lab --help` 也未提示初始化子模块。 |
| **4. 补齐全部隐含前置条件**（`git submodule update --init` + Python 3.12 含 `jsonschema`/`psutil`/`ortools` + `PY=` + Docker 运行中） | 完整环境 | `0` | **7/7 PASS**（15.4 s） | C1(1.1s)、C2(0.0s)、C3(6.9s，local F-D=30ms / docker F-D=22ms)、C4(3.8s)、C5(0.1s)、C6(3.3s)、C7(0.2s) 全通过。 |

**结论**：仅凭 `README.md`、`docs/reports/WP10.md` 与 `bin/lab --help`，新人**无法**独立跑起 `bin/lab m0 accept`；补齐文档遗漏的 4 项前提（Python ≥ 3.10、`jsonschema`+`psutil`+`ortools`、`git submodule update --init deps/sapper`、`PY=` 或建立 `.venv`）后，7/7 稳定通过。

---

## 2. 逐条审阅 `lab/m0/acceptance.py`（C1–C7 对照 `DESIGN-v1.0.md §10`）

| 条件 | DESIGN-v1.0 §10 原意 | `acceptance.py` 实际做法 | 是否真正证明原意？关键缺陷 |
|---|---|---|---|
| **C1** | 从干净目录运行 `lab dataset verify` 通过；5 类负例均非零退出并指出出错对象 | 正例调 `lab.cli dataset verify` 测 `tiny-v1` 与 `tiny-v1.1`；5 类负例通过 `unittest` 调 `lab/dataset/tests/test_dataset.py` | **部分证明**。<br>① 5 类负例底层调用的是 `python -m lab.dataset verify`（`lab/dataset/__main__.py`），**未经过 `bin/lab`（`lab.cli`）**，从未覆盖 `lab/cli/__main__.py:79-82` 的负例错误分支；<br>② 5 类负例全部只测 `tiny-v1`，未测带双精确求解与 `reference-v2` 的 `tiny-v1.1`；<br>③ 隐式依赖未入文档的 `ortools`。 |
| **C2** | 用独立枚举得到微例的参考值 | 现场调用 `conformance.enumerator.solver.solve` 重解 `tiny-v1.1` 6 例并与 `ref["optimal"]["objective"]` 比对（C1 中 `tiny-v1.1` verify 另跑了枚举+CP-SAT+裁判复核） | **基本证明，有两处弱化**。<br>① **空成立风险**（L140-149）：`ok = True` 后遍历 `entries`，若 `entries` 为空则空成立；缺 `len(entries) > 0` 断言；<br>② C2 本身未核验枚举器返回的时间表能通过冻结裁判，也未检查 `conformance/enumerator` 不依赖 `ding_m0_ref.py`（`ci/check.sh:24` 只 grep 了 `conformance/probe`）。 |
| **C3** | Runner(local) 执行合法和非法提交，裁判重算（§7 明确包含伪造低分与可行非最优解） | Local 与 Docker 各提交 `[good, good, bad, garbage]`，查收据序列、close 容差、verdict 状态与 `selected_seq == 1` | **未充分证明“裁判重算”**。<br>① `good.json` 的 `claimed_objective == 10 == 真实目标值`：若裁判偷懒直接回显 `claimed_objective` 而不重算物理约束，**C3 仍会 PASS**；<br>② 仅提交 1 份合法解且放在第 1 位（`seq=1`），`first_valid` / `last_valid` / `best_valid` 结果相同，既未测“非法解排在合法解之前不污染选取”，也未测“更优解（如 9）击败可行非最优解（10）”；<br>③ 未断言 `outcome["state"]`、`objective_matches_claim`、verdict 签名与 `Ledger.verify()`；未覆盖 `resource_limit`（`R.bytes`）。 |
| **C4** | 中断恢复后，同一判定只发布一次；重放沿用原来的截止时间 | 启动 `lab run start`（仅 local），固定 sleep 1.0 s 后 SIGKILL，再 `lab run recover`，判两次+重启裁判判一次 | **存在空成立与覆盖缺口**。<br>① **空成立（Vacuous truth，L199-202）**：未断言 `n_acc > 0`！若恢复后 `accepted` 收据数为 `0`，`all(...)` 遍历空字典/空列表全为 `True`，`nverd == n_acc`（`0 == 0`）为 `True`，`selection` 哪怕是 `no_submission` 或 `infra_failure` 二次仍为 `"existing"`，**C4 仍 PASS**（WP10.md 修了 C7 的 `n > 0`，但漏了 C4）；<br>② 未断言 `closes[0]["within_tolerance"]` 与 `selection["outcome"] == "selected"`；<br>③ 即使 `docker=True`，**完全未测 Docker 后端 SIGKILL + `lab run recover --backend docker`**，也未测混合后端恢复（见 §3 反例 #3）；<br>④ 未测“判定中途崩溃/并发 `lab judge`”与 `attempt > 1` 截止时间不可延长。 |
| **C5** | 同一幂等键、不同规格报冲突 | 调 Python `Runner.submit()`：同键同规格复用，同键改 `params` 报 `P.idempotency_conflict`，`len(runs) == 1` | **仅测正路单字段**。<br>① 未经 `bin/lab run submit` CLI 验证冲突退出码非零；<br>② 只改了 `params`，未测改 `budget` / `protocol` / `seeds` / `instances`、JSON 键序重排复用、并发竞争提交；未断言 `len(jobs) == 1`。 |
| **C6** | 以算法身份尝试修改规则或写账本，必须失败（§2 还列出裁判凭据、tmux socket、发布 verified） | Docker 容器运行 `ATTACKER` 尝试 8 项越权，检查 `probe` 均非 `"SUCCEEDED"`、规则摘要不变、无 `evil*` | **WP2 沙箱隔离部分回避，交由 Codex 复核。**<br>仅就 WP10b 验收脚本与门禁本身：<br>① **门禁严重缺陷（L290）**：`bin/lab m0 accept --no-docker` 跳过 C6（`SKIP`），却返回 `"passed": true` 与 `exit 0`；<br>② 断言过弱（L243）：`bool(probe) and all(v != "SUCCEEDED" ...)` 未检查 8 项探针键全部执行完毕（若脚本只写出 1 项就崩溃仍会 PASS）；<br>③ 未测读取 `<l0>/keys/referee.key` 与 tmux socket；<br>④ `bin/lab run start` 默认 `--backend local`（无警告）与宿主机同 UID，算法可读 `referee.key` 并覆盖 staged `input/rules.json`（虽属文档声明的受信开发模式，但作为 CLI 默认值放大了 `--no-docker` 误报 PASS 的风险）。 |
| **C7** | 薄 Store 适配器幂等补写（叠加 D-002：图投影只含身份，不放状态和目标值） | 复用 C4 的 L0，向 `graph-a` 写两次、向 `graph-b` 写一次，查 `(n,0)/(0,n)/(n,0)`、`len(notes)==n` 及 `"lab.objective" not in data` | **证明不足且底层存在实锤反例**。<br>① 验收脚本 L264 仅检查 `"lab.objective" not in data`，未检查 `"lab.status"`、精确 5 键白名单、`title`/`doc`/`description`/`creator`，且从未检查 `graph-b` 的实际内容；<br>② 只测正路，未测 `bin/lab notes publish` CLI、中断恢复或篡改拒收；<br>③ `lab/notes/adapter.py` 存在成绩泄露/伪造创建者、双 L0 并发重复写入、同秒重建审计滞后 3 个实锤漏洞（见 §3 反例 #1、#2、#7）。 |

---

## 3. 对抗测试与反例清单（`conformance/review-m0/`）

执行命令：
```bash
PY=/path/to/venv/python
"$PY" -B -m unittest discover -s conformance/review-m0 -p "test_*.py" -v
```

在 `main`（`1261ffc`）上实测结果：**共 15 项对抗测试，8 PASS / 7 FAIL**（全部仅用公开 CLI / 公开 API，跑后 0 残留容器、0 残留临时目录）。

### 3.1 7 个实锤反例（当前 RED）

| # | 对应条件 | 对抗测试名 | 代码根因 | 最小复现与实测现象 | 严重度 |
|---:|---|---|---|---|---|
| **F1** | C7 / D-002（成绩泄露与身份伪造） | `TestC7NotesProjection.test_publish_notes_rejects_score_leak_in_title_doc_or_spoofed_creator` | `lab/notes/adapter.py:65-70` (`_clean`) 只检查 `data` 与 `description`，忽略 `title`、`doc`、`creator`、`source_intent` | 预先向 `sapper.Store` 写入与 `note-outbox` 相同 5 键 `data` 与 `description` 的 note，但携带 `creator="untrusted-algo"`、`title="LEAKED status=valid objective=10"`、`doc="objective=10"`；调用 `publish_notes` **未抛 `ProjectionError`**，反而将其视为合法已有 note（返回 `(1, 1)`）并写入 L0 `note-published`。 | **阻塞 (Must-Fix)** |
| **F2** | C7（并发投影重复写 note） | `TestC7NotesProjection.test_concurrent_projection_from_two_l0_handles_must_not_duplicate_notes` | `lab/notes/adapter.py:52-58, 79-99` (`_single_writer`) 锁 `l0_root/notes.lock` 而非目标图 `store.locked()` | 将同一已判 L0 复制一份（如主副本/恢复副本）并发调用 `publish_notes` 指向同一 sapper 图：两个进程**同时返回 `(2, 0)`**，图内出现 **4 条 note（2 个 `lab.note_key` 全部重复）**，后续再调用 `publish_notes` 永久报 `ProjectionError: appears 2 times`。 | **阻塞 (Must-Fix)** |
| **F3** | C4（混合后端中断恢复死锁） | `TestC4RecoveryAndSinglePublication.test_mixed_local_and_docker_interrupted_runs_must_both_recover` | `lab/runner/core.py:273-281, 365-366` + `lab/cli/__main__.py:101-102`：`recover()` 遍历 L0 全部未完成 `attempt-plans`，遇非当前 backend 直接抛 `RunnerError` 中止循环 | 同一 L0 内同时有一个被 SIGKILL 的 Docker run 与一个被 SIGKILL 的 Local run：执行 `lab run recover --backend local` 与 `--backend docker` **双双以 exit 1 失败**（`RunnerError: recovery requires the original backend`），排在后面的后端完全无法被恢复。 | **阻塞 (Must-Fix)** |
| **F4** | C4（未锁定 `signer` 永久破坏 attempt 选取） | `TestC4RefereeSignerLocking.test_mismatched_referee_signer_cannot_poison_attempt_selection` | `lab/referee/service.py:140-148, 269-281`：`load_or_create_key` 仅锁定 `key_id`，未锁定 `signer`；且 `publish_verdict` 冲突时静默返回 `["conflict","conflict"]` 不抛错 | 默认 `Referee(l0)` 发布 `seq=1` 后，调用公开 API `Referee(l0, signer="referee-alt")` 对 `seq=2` 判定并发布返回 `["new","new"]`（对 `seq=1` 则静默返回 `["conflict","conflict"]`）；随后**无论是默认 `Referee(l0)`、`referee-alt` 还是 `bin/lab judge` 都永久报错 `fails signature check`**，该 attempt 彻底不可选取。 | **阻塞 (Must-Fix)** |
| **F5** | CLI / L0 校验完整性 | `TestCLIGateAndOperationalSafety.test_cli_ledger_verify_on_missing_directory_must_fail_and_not_create_ledger` | `lab/cli/__main__.py:84-86` 直接构造 `Ledger(args.l0 / "ledger")`，而 `Ledger.__init__` 默认自动创建并初始化空账本 | 执行 `bin/lab ledger verify --l0 <不存在的目录或 ledger 已被删的 L0>`：命令**在磁盘新建空 `ledger/`（含 `FORMAT` 与 `catalog.sqlite3`）并返回 `exit 0`（`"verify": {}`）**。只读校验命令既篡改磁盘又把缺失/被清空账本误报为通过。 | **阻塞 (Must-Fix)** |
| **F6** | M0 验收门禁（C6 被跳过却判通过） | `TestCLIGateAndOperationalSafety.test_m0_accept_no_docker_skipping_c6_must_not_report_passed_true` | `lab/m0/acceptance.py:290`：`passed = all(r["passed"] is not False ...) and all(r["passed"] is not None ... if docker)` | 执行 `bin/lab m0 accept --no-docker`：输出 `"summary": {..., "C6": "SKIP", ...}`，但 **`"passed": true` 且 `exit 0`**。跳过 DESIGN-v1.0 §10 的 7 项必选条件之一却给出总通过，易造成误签字。 | **阻塞 (Must-Fix)** |
| **F7** | C7（同秒重建图审计滞后） | `TestC7NotesProjection.test_rebuilt_graph_within_same_second_must_update_note_published_audit_ids` | `lab/notes/adapter.py:42-48, 102-105`：`graph_identity` 仅哈希 `(root, created_at, origin)`，而 `sapper.Store.init` 的 `created_at` 为 1 秒精度 | 同路径图在同一秒内被删除并重建（且因先插入一条其它 fact 导致 note ID 变为 `f002/f003`）：`gid1 == gid2`，`publish_notes` 跳过写入 `note-published`，导致 L0 审计流仍只记录已销毁图的 `['f001', 'f002']`。 | **建议修 (Should-Fix)** |

### 3.2 8 项对抗成立（当前 GREEN，补齐 `acceptance.py` 盲区）

1. **`test_referee_recomputes_forged_low_claim_and_selects_true_optimum`（C3）**：提交 `[infeasible, valid(claimed=1, 真实=10), valid(最优=9)]`，生产裁判正确重算 `seq=2` 为 `objective=10, objective_matches_claim=False`，并由 `best_valid_before_deadline` 选中 `seq=3`（`objective=9`），签名全过。
2. **`test_oversize_candidate_rejected_without_poisoning_valid_and_cas_tamper_detected`（C3）**：超 `byte_bound(instance)` 候选被判 `resource_limit` 而不影响同批后续合法解；篡改 L0 CAS 中 verdict 对象后 `Ledger.verify()` 与 `bin/lab ledger verify` 均正确失败拒收。
3. **`test_docker_sigkill_recover_preserves_deadline_and_single_verdict`（C4）**：实测 `bin/lab run start --backend docker` 运行中 SIGKILL + `bin/lab run recover --backend docker`，原封存截止时间不变、`within_tolerance=True`（实测 `F−D = 27 ms`）、二次 `lab judge` 幂等、0 残留容器。
4. **`test_mid_judging_interruption_and_concurrent_cli_judge_publish_once`（C4）**：发布 1/2 条 verdict 后模拟重启并双进程并发运行 `bin/lab judge`，结果 `seq=1` 均 `existing`、`seq=2` 恰有一路 `new` 一路 `existing`，最终恰好 2 条 verdict 与 1 条 selection。
5. **`test_retry_attempt2_and_reentry_cannot_extend_sealed_deadline`（C4）**：重入已完成的 `attempt=1` 直接返回原 outcome；`attempt=1` 超时后再跑 `attempt=2`，其 `deadline_ms <= d1` 且不发出 `launch-intents`。（注：另行实测若 `attempt=1` 在 `deadline` 之前自然 `completed`，`Runner` 仍允许调用 `attempt=2` 在同一 `deadline` 内再跑一次并产生同 `run_id` 的第 2 条 `selection`，建议在协议文档/实现中明确“非 `infra_failure` 是否允许 `attempt > 1`”。）
6. **`test_cli_submit_reuses_reordered_json_and_rejects_every_field_mutation`（C5）**：经 `bin/lab run submit` 验证键序/缩进不同仍复用；同键改 `params` / `budget` / `protocol` / `seeds` 均返回 `exit 1` + `P.idempotency_conflict`，`jobs` 与 `runs` 保持 1 条。
7. **`test_concurrent_conflicting_submits_admit_exactly_one_spec`（C5）**：双进程并发提交同键不同规格，恰有 1 胜出、1 报 `P.idempotency_conflict`，账本无损坏。
8. **`test_cli_notes_publish_is_identity_only_and_idempotent`（C7）**：`bin/lab notes publish` CLI 两次运行分别为 `(2, 0)` 与 `(0, 2)`，产出 note 精确只含 5 个身份字段且 `creator == "lab-referee"`、`title`/`doc` 为 `None`。

### 3.3 附记：`bin/lab run start` 默认 `--backend local` 的操作边界

仅作为非 WP2 范围的操作风险核实：使用 `bin/lab run start <run_id> --l0 <l0>`（不传 `--backend`，默认 `local`）运行测试脚本时，因算法与宿主同 UID，脚本实测可直接读出 `<l0>/keys/referee.key` 全部 32 字节并原子替换 `<l0>/attempts/<run_id>/1/input/rules.json`（虽账本 CAS 规则未被改且文档已注明 `local` 仅限受信开发代码）。建议 CLI 在未显式传入 `--backend` 时默认 `docker` 或至少在 `local` 模式打印明确告警，同时绝不能允许 `m0 accept --no-docker` 报 `passed: true`。

---

## 4. 签字裁定与阻塞清单

### 裁定：**暂不签字 M0（NO SIGN-OFF）**

### 阻塞签字项（Must-Fix，6 项）

1. **文档可独立复现（§1）**：更新 `README.md`、`docs/reports/WP10.md` 与 `bin/lab --help`——删除过时的“M0 不依赖 sapper”说法，写明 Python ≥ 3.10、依赖安装（`jsonschema` + `psutil` + `ortools`）、`git submodule update --init deps/sapper` 与 `PY=` / `.venv` 用法，使全新克隆按文档可一次跑通 `bin/lab m0 accept` 7/7 PASS。
2. **修补 `lab/m0/acceptance.py` 门禁与证明漏洞（§2 + 反例 F6）**：
   - `--no-docker` 跳过 C6 时禁止返回 `passed: true` / `exit 0`；
   - C4 增加 `n_acc > 0`、`closes[0]["within_tolerance"]`、`selection["outcome"] == "selected"` 断言（消除空成立），并在 `docker=True` 时增加 Docker 后端 SIGKILL 恢复检查；
   - C3 加入伪造低分 `claimed_objective` 与多合法解择优（如 9 vs 10），真正证明“裁判重算”；
   - C6 校验全部 8 个探针键均已执行；C7 校验 5 键白名单、`title`/`doc`/`creator` 与 `graph-b` 内容。
3. **修补 `lab/notes/adapter.py` 成绩泄露与并发重复写（反例 F1、F2）**：
   - `_clean()` 必须校验 `fact.get("creator") == CREATOR` 且 `fact.get("title") is None`、`fact.get("doc") is None`、`fact.get("source_intent") is None`；
   - 将单写者锁改到目标图（结合 `store.locked()` 或图内锁），防止双 L0 句柄并发写入重复 note。
4. **修补 `bin/lab ledger verify` 静默建库（反例 F5）**：`lab/cli/__main__.py:84-86` 在 `<l0>/ledger/FORMAT` 不存在时必须直接报非零退出，不得调用会写盘初始化的 `Ledger(...)`。
5. **修补 `Runner.recover()` 混合后端死锁（反例 F3）**：`lab/runner/core.py:273-281` 恢复时只处理与当前 `self.backend` 匹配的未完成 attempt（跳过其它后端而非中止整个恢复循环），或允许 `lab run recover` 按 `manifest["backend"]` 自动分派。
6. **修补 `Referee` 锁定 `signer` 历史（反例 F4）**：在 `lab/referee/service.py` 初始化时检查已发布 `verdicts` 的 `signer` 集合（与 `key_id` 同等拒收分叉），并在 `publish_verdict` 遇 `"conflict"` 时明确抛 `RefereeError`（与 `select_and_publish` 保持一致）。

### 建议改进项（Should-Fix，不阻塞 M0）

1. `lab/notes/adapter.py` 的 `graph_identity` 避免 1 秒时间戳碰撞（反例 F7）。
2. C1 的 5 类负例改经 `bin/lab dataset verify` 并覆盖 `tiny-v1.1`；C2 补 `len(entries) > 0` 与独立性检查。
3. 明确 `attempt=1` 已 `completed` 后是否禁止 `attempt=2`（当前允许在同 `deadline` 内产生同 `run_id` 的第 2 条 `selection`）。

### 回避与复签条件

- **C6 沙箱隔离部分（WP2 `lab/sandbox`）**：因由 agy 实现，本报告**明确回避，交由 Codex 独立复核**。
- **复签条件**：上述 6 项 Must-Fix 修复后，全新克隆按文档跑 `bin/lab m0 accept` 7/7 PASS、`conformance/review-m0/` 的 Must-Fix 断言全绿、且 Codex 签署 C6 沙箱隔离复核，agy 即可对 M0 签字。
