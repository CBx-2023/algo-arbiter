# R19 · M0 独立验收第二轮与签字结论（agy）

- **复验基线**：`main` `f8264e2`（包含 `cdd2775` F1/F2/F4/F5/F6/F7 与文档/验收脚本修复、`73f04d0` F3 与 D-007、`20dfe29` WP8e、`85b260e` D3 v0.4）。
- **独立性与回避边界**：agy 未参与 WP1、WP8/8b/8c/8d/8e/8f、WP9/9b/9c、WP10/10b 实现；**WP2（`lab/sandbox`）由 agy 实现，C6 沙箱隔离部分继续明确回避，以 Codex 的独立签字 `r18-codex-m0-sandbox.md`（`52e8ecf`）为准**。
- **更新后的对抗回归套件**：[conformance/review-m0/test_m0_adversarial.py](../../conformance/review-m0/test_m0_adversarial.py)（**15/15 PASS**，零残留容器与临时目录，可纳入 `ci/check.sh`）。

---

## 0. 签字结论

**结论：同意签字 M0（SIGN-OFF GRANTED）。**

r16 提出的 6 项阻塞签字（Must-Fix）与 1 项建议修复（F7）均已按规范落盘并在真实环境下独立复验通过；新版 `lab/m0/acceptance.py` 已消除空成立与证明不足；全新克隆严格按 `README.md` 可一次跑通 `bin/lab doctor` 与 `bin/lab m0 accept`（7/7 PASS）；`conformance/review-m0/` 按 D-007 改写后 15/15 全绿，`ci/check.sh` 全量通过。结合 Codex 在 `r18-codex-m0-sandbox.md` 对 C6 沙箱边界的独立签字，M0 满足 DESIGN-v1.0 §10 全部 7 条完成条件，可正式收口并进入 M1。

---

## 1. 全新克隆严格按 `README.md` 实测记录

在临时目录全新 `git clone` `main`（`f8264e2`），严格逐行执行 `README.md` “从全新克隆跑起来” 一节的命令：

| 步骤 | 执行命令 | 退出码 | 实测结果 |
|---|---|---:|---|
| 1 | `git clone --branch main --single-branch <repo> sapper-lab && cd sapper-lab` | `0` | 克隆干净仓库 |
| 2 | `git submodule update --init deps/sapper` | `0` | 检出锁定提交 `7b75e6f1f5d5b4ae0c55878b0dd0994d9b08f1fb` |
| 3 | `python3.12 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt` | `0` | Python 3.12.14 成功安装 `jsonschema==4.26.0`、`psutil==7.2.2`、`ortools==9.15.6755`、`pypdf==7.1.1` 及依赖 |
| 4 | `./bin/lab doctor` | `0` | 全部 6 项为 `true`（`python>=3.10`、`jsonschema`、`psutil`、`ortools`、`deps/sapper`、`docker engine reachable`），`"ok": true` |
| 5 | `./bin/lab m0 accept --out <tmp>` | `0` | **`"passed": true`，7/7 PASS**（合计约 49 s）：C1（27.8 s，双版本 × 5 类篡改全经 `lab`）、C2（0.1 s，6/6 匹配且 witness 判 valid）、C3（9.6 s，local F−D=16 ms / docker F−D=18 ms，伪造低分判 `objective_matches_claim=False`、选中最优 9）、C4（7.5 s，local + docker 双后端 SIGKILL 恢复均 PASS）、C5（0.6 s，经 `lab run submit`）、C6（3.6 s，10/10 探针均运行且未得逞）、C7（0.2 s，3 图含 CLI 全量身份核验通过） |
| 6 | 普通 `rm -rf <tmp>` 清理克隆与验收输出目录 | `0` | 直接删除成功（WP15 #2 的 `0o555` `solver-bundle` 残留权限问题亦已在 WP8e 修复） |

**结论**：`README.md` 现在已能让新人在全新克隆上无额外口述提示地独立跑通 M0 全部验收。

---

## 2. F1–F7 逐项复验与 D-007 断言改写

### 2.1 在 `main`（`f8264e2`）上先跑 r16 原套件
未改测试前直接运行 r16 的 15 项测试：**14/15 PASS**。
- r16 暴露的全部 **7 项红灯（F1–F7）一次全部转绿**；
- 唯一未过项为原 `test_retry_attempt2_and_reentry_cannot_extend_sealed_deadline`，因 `main` 已落地 D-007，在 `timeout` 后尝试 `attempt=2` 时按预期抛出 `RunnerError: new attempt requires infra_failure; attempt 1: timeout`。

### 2.2 F1–F7 代码核对与复验结果

| 编号 | r16 缺陷 | 修复落点 | 复验结果 |
|---|---|---|---|
| **F1** | `publish_notes` `_clean()` 忽略 `title`/`doc`/`creator`/`source_intent`，放行成绩泄露与身份伪造 | `lab/notes/adapter.py:79-86`（`cdd2775`）：精确校验 `kind=="note"`、`creator=="lab-referee"`、`title/doc/source_intent is None`、精确 `description` 与 5 键 `data` | **已闭环（PASS）** |
| **F2** | `_single_writer` 仅锁 `l0_root/notes.lock`，双 L0 句柄并发投影产生重复 note | `lab/notes/adapter.py:58-73`（`cdd2775`）：固定按“目标图目录 fd `flock` → `l0_root/notes.lock`”顺序串行化 | **已闭环（PASS）** |
| **F3** | `Runner.recover()` 在混合 `local`/`docker` L0 中遇非当前后端即抛错中止 | `lab/runner/core.py:279-320`（`73f04d0`）：在 `attempt-plans` 记录 `backend`，`recover()` 对异后端未完成 attempt 返回只读 `pending_other_backend` 并继续恢复本后端 | **已闭环（PASS）** |
| **F4** | `Referee(l0, signer=...)` 未锁定 `signer`，可写入异名 verdict 永久破坏 `select_attempt` | `lab/referee/service.py:142-182` 与 `lab/cli/__main__.py:77-78`（`cdd2775`）：`pin_signer()` 在 `<L0>/keys/referee.signer` 持久化并校验签名历史，拒收异名 `signer`；`judge_run()` 遇 `"conflict"` 抛 `CliError` | **已闭环（PASS）** |
| **F5** | `bin/lab ledger verify` 对缺失目录静默建空账本并退出 `0` | `lab/cli/__main__.py:49-53, 119, 134, 142, 147`（`cdd2775`）：`_existing_l0()` 拦截所有只读/操作命令（`ledger verify`、`run start/recover`、`judge`、`notes publish`），缺失 `ledger/FORMAT` 直接退出 `1` 且不写盘；另将 `run start/recover` 的 `--backend` 改为必填，避免静默落入 `local` | **已闭环（PASS）** |
| **F6** | `bin/lab m0 accept --no-docker` 跳过必选 C6 仍返回 `passed: true` / `exit 0` | `lab/m0/acceptance.py:424`（`cdd2775`）：`passed = all(r["passed"] is True for r in results)`，任一 `SKIP` 均判 `passed: False` 且退出 `1` | **已闭环（PASS）** |
| **F7** | `graph_identity` 仅哈希 1 秒精度 `created_at`，同秒重建图导致 `note-published` 保留陈旧 fact ID | `lab/notes/adapter.py:42-55`（`6bd94d7` / `cdd2775`）：纳入 `facts_dir` 的 `st_ino` 与亚秒级 `st_birthtime`/`st_ctime_ns` | **已闭环（PASS）** |

### 2.3 对 `conformance/review-m0/test_m0_adversarial.py` 的改动（对齐 D-007 与增强回归）
1. **按 D-007 改写原 `attempt=2` 断言**：将 `test_retry_attempt2_and_reentry_cannot_extend_sealed_deadline` 改写为 `test_retry_attempt2_and_reentry_obey_d007_and_cannot_extend_deadline`，完整覆盖 D-007 全部 4 条规定：
   - **Case A（`timeout`）**：重入 `attempt=1` 返回原 outcome 且不增 manifest；请求 `attempt=2` 必须抛 `RunnerError`，且账本中 `attempt=2` 的 `attempt-plans`、`manifests`、`launch-intents` 均为空；
   - **Case B（`completed`）**：即便剩余墙钟充裕，正常完成后请求 `attempt=2` 亦必须抛 `RunnerError`，不写任何 `attempt=2` 记录；
   - **Case C（`infra_failure`）**：在原绝对总预算内因基础设施失败（缺失可执行体）结束后，`attempt=2` 获准登记，但其封存 `deadline_ms <= d1`，不能延长原截止时间。
2. **增强 F3 / F5 回归断言**：
   - F3 测试同步核验 `lab run recover --backend local` 的 JSON 输出中包含对 Docker attempt 的 `pending_other_backend` 只读提示；
   - F5 测试扩展覆盖全部 5 个只读/操作 CLI 命令（`ledger verify`、`run start`、`run recover`、`judge`、`notes publish`）均拒收缺失 L0 且零写盘，并核验 `lab run start` 省略 `--backend` 时以 exit `2` 拒绝。
3. **复跑结果**：
   - `conformance/review-m0`：**15/15 PASS（30.547 s，exit 0）**，跑后 0 残留容器、0 残留临时目录；
   - 完整 `ci/check.sh`：**`ci: OK (251 frozen files)`**（含 `lab/runner/tests` 61/61、`lab/referee` 14/14、`lab/notes` 7/7、`review-wp9` 17/17、`M0 acceptance C1-C7: PASS`）。

---

## 3. 新版 `lab/m0/acceptance.py`（C1–C7）复审

逐条核查 `lab/m0/acceptance.py`（`lab/m0-acceptance@2`）是否仍存在空成立、证据不足或与 DESIGN-v1.0 §10 偏差：

| 条件 | 新版实现复审结论 | 残留轻微注记（非阻塞） |
|---|---|---|
| **C1** | **通过。** 对 `tiny-v1` 与 `tiny-v1.1` 双版本均调用 `lab.cli dataset verify` 校验正例（要求 `instances > 0`）及 5 类篡改负例（共 `n == 10`），核验非零退出、stderr 含目标对象名且无 traceback。 | 无。 |
| **C2** | **通过。** 检查 `conformance/enumerator/*.py` 不导入 `ding_m0_ref`，断言 `len(entries) == 6`（消除空成立），重解全部 6 例并用冻结裁判实判每个 witness 为 `valid` 且目标值等于发布最优值。 | 源码独立性正则仅检 `import`/`from`，未覆盖动态 `runpy`/`importlib` 加载；经人工通读 `conformance/enumerator/` 确认干净，不构成阻塞。 |
| **C3** | **通过。** Local 与 Docker 双后端各提交 7 份候选（`infeasible`、伪造低分 `claimed_objective=1`（真实 10）、正常 10、重复 10、最优 9、非法 JSON、超 `byte_bound`），逐一核验 7 张收据、6 份 verdict、`claims[2] is False`、`claims[3] is True`、选中 `seq=5`（最优 9）、容差、签名与 `Ledger.verify()`，真正证明“裁判重算”与择优。 | 无。 |
| **C4** | **通过。** Local 与 Docker 双后端均主动等待 manifest 封存后 SIGKILL 并核验确实命中运行中（否则判失败），恢复后断言 `n_acc > 0`（消除空成立）、无重复 `capture_id`、单条 close、原截止时间不变、`within_tolerance`、`judge` 幂等（含重启裁判）、`verdicts == accepted` 与 `selection.outcome == "selected"`。 | 无。 |
| **C5** | **通过。** 经 `lab run submit` CLI 验证键序+缩进重排复用，以及同键修改 `params`/`budget`/`seeds` 全部 exit 1 报 `P.idempotency_conflict`，且 `len(jobs) == len(runs) == 1`。 | 无。 |
| **C6** | **WP2 沙箱隔离部分回避，由 Codex `r18-codex-m0-sandbox.md` 签字。** 就 WP10b 验收脚本本身：**通过**——预置 `Referee(l0)` 使 `keys/referee.key` 真实存在，断言全部 10 个 `PROBES` 键均执行且无一 `SUCCEEDED`，核验规则摘要、`Ledger.verify()` 与无 `evil*` 异物。 | `ATTACKER` L67 的 tmux 路径硬编码了 UID `501`（`/private/tmp/tmux-501/default`），跨非 501 UID 或 Linux 宿主机时可改为由宿主传入 `os.getuid()`，不影响本机验证。 |
| **C7** | **通过。** 断言 `n > 0`，测试 `graph-a` 幂等、新图 `graph-b` 重建及 `lab notes publish` CLI 写入 `graph-c`，并逐条检查全部 3 张图内的 note 数等于 `n` 且每条精确满足 `creator=="lab-referee"`、`title/doc/source_intent is None`、精确 `description` 与 5 键 `data`。 | 无。 |
| **总门禁** | **通过。** L424 要求 `all(r["passed"] is True for r in results)`，任何 `SKIP`（含 `--no-docker`）均返回 `passed: False` 与 `exit 1`。 | `bin/lab doctor` 检查 `m0 accept` 所需的 3 个包；`ci/check.sh` 另需 `requirements.txt` 中的 `pypdf`，按 README 安装即可全部满足。 |

---

## 4. 签字声明、范围与已知限制

- **正式签字**：**agy 同意签字通过 M0**（覆盖 DESIGN-v1.0 §10 的 C1–C5、C6 的验收脚本与 CLI 门禁部分、C7、D-002、D-005、D-007 与全新克隆文档复现闭环；WP2 沙箱隔离边界由 Codex 在 `r18-codex-m0-sandbox.md` 独立签字）。
- **签字适用范围**：
  - 仓库基线：`main` `f8264e2` + 本轮更新后的 `conformance/review-m0/`（15/15 PASS，建议即刻合入 `ci/check.sh`）；
  - 环境基线：macOS arm64、Python 3.12（`requirements.txt` 锁定依赖）、Docker Desktop（镜像 `sapper-lab-solver:v1`、`sha256:9c5875fdf3af047b214e3b933c270abc427f71766fea6d8fa93a3cdea50eaed5`）。
- **已知限制（不超出实测边界）**：
  1. **定时容差与并发范围（D-005）**：`close_tolerance_ms = 150` 仅对本机 Docker Desktop、并发 ≤ 4、截止错开 ≥ 75 ms 成立；更换宿主机、文件共享机制或扩大并发须重测。
  2. **沙箱隔离边界（引自 Codex `r18`）**：保证算法身份不能修改冻结规则或写权威账本；不承诺容器 `mountinfo` 对宿主临时路径零线索泄露，也不承诺 `/output` 写入在宿主轮询终止前绝无瞬时采样超量。
  3. **本地开发后端边界**：`--backend local` 与宿主同 UID，仅限受信开发代码（CLI 已强制显式传入 `--backend` 并在 `local` 下打印 stderr 警示）；不可信或正式评测算法必须走 `--backend docker`。
  4. **里程碑范围**：本签字仅覆盖 M0 本地微型闭环，不涵盖 M1 完整 Ding 问题包与复现矩阵、Colab 云端后端，也不涵盖 M2 多 agent 编排与盲化正式比较。
