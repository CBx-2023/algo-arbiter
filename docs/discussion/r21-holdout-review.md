# R21 · holdout 服务（`lab/holdout/`）独立复审（M2 正式研究之前）

- **复审者**：Claude（独立复审身份，未参与 `lab/holdout/` 的实现与收尾）
- **复审对象**：`lab/holdout/`（`service.py`、`derivation.py`、`storage.py`、`__main__.py` 及其测试），以及与它衔接的 `lab/daemon/`（`input.list` / `input.path` / `dev.run` 的输入解析）、`lab/runner/`、`lab/ledger/store.py`
- **对照文件**：`docs/tasks/codex-batch20.md`、`packages/scheduling/generator/v1/holdout/holdout_spec.json`、DESIGN-v1.0 §6.5、D3 §10、`docs/design/MVP.md`
- **基线提交**：`review-holdout@46aa627`（`lab/holdout/` 最后改动于 `36cb7c2`）
- **对抗测试**：`conformance/review-holdout/`，共 27 项：**17 GREEN**（性质成立），**10 RED**（对当前代码失败，对应下文的缺陷）。全部在 `mktemp` 临时 L0 中运行，未读 `~/.sapper-lab/`，未联网，未用 Docker。

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python
"$PY" -B -m unittest discover -s conformance/review-holdout -p 'test_*.py' -v   # 约 55 秒
```

---

## 0. 结论

主体设计是可靠的：承诺方案（32 字节随机盐的 `sha256`）同时具备隐藏性和绑定性；批准记录绑定"对象摘要 + 动作 + 研究 + 有效期"，并在发布批次之前复查一次；派生在 SIGKILL、ENOSPC 和并发下都收敛到盐值唯一决定的那一批；席位侧经守护进程**结构上**碰不到 holdout（输入解析是两个公开 catalog 的封闭白名单）；`verify` 拒绝一切语义篡改。

但有 3 项必须在正式研究之前修：碰撞之后没有符合规格、可审计的恢复路径；派生代码本身没有被预登记钉住；holdout 私有 Runner 默认用不隔离的本地后端，且与所有研究的盐放在同一棵目录树下。

### 必须在正式研究前修（共 3 项）

| 编号 | 问题 | 位置 | RED 测试 |
|---|---|---|---|
| **R21-M1** | 筛查碰撞后整个研究永久终止，规格要求的"递增盐纪元"没有实现。唯一出路是换一个新的研究 ID，新 ID 与被拒的那次没有任何关联，等于一次不留痕迹的重抽。按正式研究的规模，碰撞概率不可忽略（实测见下） | `derivation.py:158-162`、`service.py:126-127,138-143`；规格 `holdout_spec.json` `on_collision_action` | `test_crash_determinism.CollisionPolicy.test_collision_follows_spec_salt_epoch_policy` |
| **R21-M2** | 冻结计划钉住了生成器源码，却没有钉住 `lab/holdout/derivation.py`。种子映射（HMAC 截断、消息格式）和筛查都在这个文件里。它一改，同一份预登记和批准就会派生出另一批，旧代码与新代码各自"复核通过" | `derivation.py:25,72-79`（钉住的范围）；`derivation.py:147-148`（未钉住的映射） | `test_crash_determinism.UnpinnedDerivationCode.test_changed_seed_mapping_is_refused` |
| **R21-M3** | holdout 私有 Runner 用默认的 `LocalProcessBackend` 构造（"仅供可信开发，无文件系统隔离"），根目录又在存放全部研究盐值的同一个 L0 之下。MVP 第 5 步正要在这个 Runner 里跑候选代码。实测：候选进程读到了本研究的盐，也读到了 L0 中另一个尚未公开的研究的盐 | `service.py:41-44,133`、`storage.py:85-86`、`lab/runner/core.py:113-120`、`lab/runner/backend.py:291-292` | `test_secrecy_gate.PrivateRunnerBackend.test_candidate_in_private_runner_cannot_read_salts` |

**数量**：必须改 3（即上表 3 项）· 建议改 8 · 可以保留 10 · 未证实 6。

---

## 1. 必须改

### R21-M1 · 碰撞即终止，与规格的"递增盐纪元"不符，正式规模下概率不可忽略

- **位置**：`lab/holdout/derivation.py:158-162`（批内与对公开分区的 `seen & markers`）、`lab/holdout/service.py:138-143`（写 `holdout-rejections`）、`service.py:126-127`（此后永远拒绝）。规格 `holdout_spec.json`：`"on_collision_action": "reject_batch_and_increment_salt_epoch_before_unblinding"`。
- **失败场景**：
  1. 正式研究预登记 27 层、每层 N 个实例。派生时 `n6_m3_L1` 层的两个 holdout 实例恰好共享 `parent_skeleton`。这个签名忽略全部时间，只看机器形状和 `(qty, 路线)` 多重集；该层的骨架空间很小。
  2. 整个研究被永久拒绝，`preregister` 返回同一个承诺，`derive` 永远拒绝。
  3. 要继续，只能新开一个研究 ID，得到新盐、新承诺、新批准。账本里没有任何字段把新研究和被拒的旧研究联系起来。批准人只看到摘要（见 R21-S7），无法察觉这是同一主张的第二次抽样。于是"不重抽"只在单个研究 ID 内成立。
  4. 另外，批内两个**独立**的 holdout 抽样共享骨架，算不上泄漏（规格的 `same_parent_near_neighbor_screening` 针对的是 holdout 对公开分区的亲缘）。把批内筛查也作为拒绝条件，抬高了拒绝率。
- **实测拒绝率**（随机盐，`derive_batch` 原样运行）：

  | 计划 | 拒绝 / 试验 | 主要原因 |
  |---|---|---|
  | 仅 `n6_m3_L1`，每层 20 | 0 / 400 | — |
  | 仅 `n6_m3_L1`，每层 50 | 5 / 400（另一轮 5 / 200） | `parent_skeleton` |
  | 仅 `n6_m3_L1`，每层 100 | 32 / 400（8%） | `parent_skeleton` |
  | 仅 `n6_m3_L1`，每层 200 | 112 / 400（28%） | `parent_skeleton` |
  | 全部 27 层，每层 5 | 0 / 100 | — |
  | 全部 27 层，每层 50 | 2 / 150（另一轮 5 / 50；合计 7 / 200 ≈ 3.5%） | 全部为 `n6_m3_L1` 的 `parent_skeleton`（批内与对公开分区各有） |
  | 全部 27 层，每层 20 | 3 / 200（1.5%） | `n6_m3_L1` 的 `parent_skeleton`：2 次批内、1 次对公开分区 |

  （以上都是几百次试验的小样本，只用来说明数量级：每层几十个实例时约为百分之几，每层上百个时达到两位数百分比。全量计划在每层 20 时仍有拒绝，而单层 `n6_m3_L1×20` 的 400 次为 0，差别在抽样噪声之内。）

  对 `n6_m3_L1` 单独抽 20000 个实例：只有 17509 种骨架，碰撞对 2792 个；其他层（如 `n6_m3_L2`、`n10_m3_L1`）只有约 12–66 对。
- **复现**：`COLLIDING_SALT`（测试内硬编码，离线搜到，仅供测试）配 `n6_m3_L1×50` 计划，用 `plant_salt` 预置后走 `preregister → approve → derive`：GREEN 测试 `test_natural_collision_is_terminal_without_redraw` 证实被拒且不重抽；RED 测试 `test_collision_follows_spec_salt_epoch_policy` 证实拒绝记录中没有任何纪元信息。
- **修复要点**：二选一，并写进 holdout_spec 和 DESIGN。(a) 按规格实现盐纪元：同一研究的 `salt_epoch` 递增，新纪元的承诺写入一条引用被拒记录的新预登记，需要单独批准，全部纪元在退役时一并公开；(b) 或者修改规格，明确"拒绝即终止"，并让新研究必须引用被拒的研究。此外，批内的 `parent_skeleton`（以及 `parent_one_job`）是否算拒绝条件要重新定义，或者按层的骨架熵给出预算上限。

### R21-M2 · `derivation.py` 不在冻结计划的钉住范围内

- **位置**：`derivation.py:25`（`GENERATOR_FILES` 只列生成器的 6 个文件）、`derivation.py:72-79`（`frozen` 钉住的字段）。未被钉住的协议部分：`derivation.py:147-148`（`canonical_jcs([SEED_DOMAIN, plan_digest, cfg.key, replicate])` 和 `[:6]` 截断），`derivation.py:85-120`（筛查签名），`lab/dataset/verify.py`（`pinned`）。`holdout_spec.json` 只公开了子流公式，派生种子 `derived_seed` 怎样从盐算出，只写在这个未钉住的文件里。
- **失败场景**：
  1. 研究预登记并获批之后，仓库合入了一次 `derivation.py` 的改动（重构 HMAC 消息格式、改截断位数、改层的遍历顺序）。
  2. `derive` 的自检 `freeze_plan(frozen_plan) == frozen_plan` 照样通过，因为钉住的输入一个都没变，但派生出另一批实例。
  3. 退役后，第三方用当时的代码复核，"通过"的是新的那一批；用退役时的 HEAD 复核旧批次，则失败，而发布文件里没有记录需要检出哪个提交。批准所绑定的对象不能唯一决定批次。
- **复现**：RED `test_changed_seed_mapping_is_refused`。在影子目录里放一份生成器的完整副本，把 `derivation.py` 中的 `[:6]` 改为 `[:7]` 后加载。结果：同一份冻结计划被接受（`manifest["plan"]` 相同），`entries` 不同。
- **修复要点**：把 `lab/holdout/derivation.py`、`lab/dataset/verify.py` 和 `canonical_jcs` 所在文件加入 `generator_sources`（或另设 `derivation_sources`）；同时把 `derived_seed` 的映射写进 `holdout_spec.json` 的公开协议；发布文件附上派生时的 git tree 摘要。

### R21-M3 · 私有 Runner 默认不隔离，且与所有盐同处一个 L0（潜在问题，正式评测接入时即成为现实）

- **位置**：`service.py:41-44`（`runner_path` 位于 `self.root` 下）、`service.py:133`（`Runner(self.runner_path(study))`，未指定 backend）、`storage.py:85-86`（`<L0>/holdout-secrets/<key>/salt`）、`lab/runner/core.py:120`（默认 `LocalProcessBackend()`）、`lab/runner/backend.py:291-292`（"Trusted development only: no filesystem/network isolation"）。`docs/design/MVP.md` 第 5 步："在 holdout 的私有 Runner 中，候选与 BGA 基线逐个配对运行"。
- **失败场景**：正式评测接入时，有人照 `derive` 的写法构造 `Runner(service.runner_path(study))`，提交候选（即席位写的求解器代码）。候选以操作员 UID 运行，从工作目录向上找到 `holdout-secrets/`，读出**同一 L0 中所有研究**的盐，包括别的、尚未公开的研究，再写到任何可写位置或混进输出。盐一旦泄露，对应研究的整批 holdout 都能被离线重算。
- **复现**：RED `test_candidate_in_private_runner_cannot_read_salts`。derive 之后另预登记一个研究 `Unrelated`，再在私有 Runner 中提交一个 20 行的 `solver.py`。结果：两份盐都被读出（断言信息只打印个数）。
- **说明**：当前 `derive` 本身不执行任何代码，所以今天还不可利用。但这个默认值和目录布局正好落在下一步要接的路径上。`DockerBackend` 只挂载 `/input`、`/solver`、`/output`（`docker_backend.py:3-4`），用它就能挡住。
- **修复要点**：(a) holdout 的 Runner 构造集中到一个工厂里，拒绝 `LocalProcessBackend` 这类非容器后端；(b) 盐放到与 Runner 状态不相交的目录（例如 L0 的兄弟目录），各研究的盐分目录存放；(c) 加一条验收：候选进程在私有 Runner 中读不到 `holdout-secrets`。

---

## 2. 建议改

### R21-S1 · 孤立的盐会被重新绑定到另一份计划上
- **位置**：`service.py:70-76`（先写 intent，再 `read_salt(create=True)`）、`storage.py:127-136`（只要盐文件存在就直接采用）。
- **场景**：L0 的 `ledger/` 丢失或被回滚到较早的备份，盐文件还在。操作员（或脚本）对同一研究 ID 用另一份主张或计划重新预登记，服务沿用旧盐。结果，已经公开的承诺同时能打开两份不同的预登记。只持有承诺值的第三方无法区分这两份。
- **复现**：RED `test_crash_determinism.SaltBinding.test_orphaned_salt_is_not_rebound_to_another_plan`（删掉 `l0/ledger` 后重新预登记，两次承诺相同）。
- **修复**：盐文件旁边写一个绑定 intent 摘要的标记（或把 intent 摘要并进盐目录名）；遇到没有对应账本记录的已有盐，拒绝并要求人工处理。

### R21-S2 · 导出失败也会消耗揭盲闸门，此后导出不再需要有效批准
- **位置**：`service.py:200-207`。退役回执先追加，之后才在 `export_release` 中校验目标路径（`storage.py:162-168`）。只要 `prior` 存在，`service.py:191-192` 就不再检查批准。
- **场景**：揭盲批准的有效期很短；第一次 `retire --out` 写错目录，失败，盐并没有公开，但回执已经落账。批准过期后，任何人用 L0 都能把盐导出到任意位置任意多次，没有一条有效的批准记录对应这次实际的公开。
- **复现**：RED `test_retire_verify.RevealGateConsumedByFailedExport.test_failed_export_then_expired_approval`。
- **修复**：先 `release_path()` 预检，或者在导出成功后才追加回执；对 `prior` 存在时的再导出，也要求一条在有效期内的揭盲批准（或者把导出路径绑定进回执）。

### R21-S3 · `verify` 接受非规范的发布字节（重复键、额外字段）
- **位置**：`service.py:213`（`json.loads` 默认后键覆盖前键）、`service.py:211-227`（从不比较 `encode(doc) == raw`，也不检查字段集合）。
- **场景**：有人转发一份"发布文件"，把第一个 `"manifest"` 键改成只含 1 个实例的假清单，真清单作为第二个同名键留着。Python 的 `verify` 只看到后一个键，判为通过。用先到先得的 JSON 解析器（不少语言的默认行为）或人工阅读，看到的却是假清单。额外的顶层字段（例如附带的"实例说明"）同样会随着一份"已复核"的文件一起被信任。
- **复现**：RED `test_duplicate_manifest_key_is_rejected`、`test_extra_top_level_fields_are_rejected`。
- **修复**：要求 `raw == canonical_jcs(doc)`，并要求顶层键集合恰为 `{schema, preregistration, manifest, salt_hex}`。同时考虑在 `verify` 的输出中给出 `sha256(raw)`，与退役回执中的 `release_digest` 对照。

### R21-S4 · Python API 的异常信息带有隐藏的 holdout 实例摘要
- **位置**：`lab/ledger/store.py:164,166`（`missing object {digest}` / `corrupted object {digest}`），经 `service.py:157,163` 抛出；`lab/runner/core.py:146`（`registration rejected: {errors}`）同理。`HoldoutError` 的文档字符串承诺"不含隐藏标识"，但其他异常类型没有这一层保护。
- **场景**：CLI 只打印异常类型（GREEN 测试已证实），但 MVP 将由编排代码直接调用 `Holdout`。只要它把 `str(exc)` 写进日志、报告或事件流，未揭盲的实例摘要就会进入席位可能读到的位置（holdout_spec 的 `forbidden_in_repo` 包含 `unblinded_holdout_instance_digests`）。
- **复现**：RED `test_secrecy_gate.HiddenIdentifiersInExceptions`（删掉一个 Runner CAS 对象，`derive` 的异常文本中含该实例摘要）。
- **修复**：`Holdout` 的公开方法统一把非 `HoldoutError` 包成无内容的 `IntegrityError("holdout integrity check failed")`，原始异常只留在调用栈中，且 `from None`。

### R21-S5 · 暂存的盐被逐字节采信，全零也照收
- **位置**：`storage.py:145-157`。"崩溃前已写的前缀保留，补齐剩余字节"。
- **场景**：断电后，部分文件系统会出现文件长度已经更新、数据块却没落盘的情况，读出来是零。盐此时还没有承诺，保留前缀没有任何好处；但如果保留下来的是 32 个零字节，承诺就成了 `sha256(0^32)`，人人可算，整批 holdout 可被任何人重算。
- **复现**：RED `test_zero_filled_staged_salt_is_not_adopted`（预置 32 字节全零的 `salt.preparing`，`read_salt(create=True)` 直接返回全零）。代码行为已证实；APFS 上断电能否真的留下全零文件，**未证实**（见 U2）。
- **修复**：未承诺的暂存文件一律丢弃，重新抽 32 字节；只有已经 `rename` 成 `salt` 的文件才算数。

### R21-S6 · 导出过程中被 SIGKILL，会留下一份 0644、含盐值的暂存文件，重试也不清理
- **位置**：`storage.py:176-194`。`.retirement-*` 先 `fchmod 0644` 再 `link`，只有进程活着时 `finally` 才会删除它。
- **场景**：在 `retire` 的 fsync 处被杀（实测在 9 个持久化点中的第 8 个），发布目录里留下 `.retirement-XXXX`（0644，含 `salt_hex`）。重试会成功写出正式文件，但不删除旧的暂存文件。揭盲已经获批，所以危害有限；问题在于这份副本不在任何回执里，操作员如果改主意换目录发布，它也不会被清掉。
- **复现**：RED `test_crash_determinism.KillSeries.test_killed_export_leaves_no_salt_copy`（`[(8, '0o644', True)]`）。
- **修复**：暂存文件保持 0600，`link` 之后再给正式文件 `chmod 0644`；`export_release` 开头清理同一目录下属于本操作员的 `.retirement-*`。

### R21-S7 · 批准人只能看到摘要，看不到它承诺的内容；批准主体是写死的
- **位置**：`__main__.py:15`（命令只有 preregister/approve/derive/close/retire/verify，没有显示预登记或关闭记录公开内容的命令）、`service.py:92`（`subject` 写死为"Claude，依 D-006"）。
- **场景**：D3 §10 要求批准"被批准对象的摘要一变，原批准作废"。这一点做到了，但批准人拿到的只是一个 `sha256:`，CLI 无法据此列出主张、计划和承诺来复算。若要识别 R21-M1 中"同一主张换研究 ID 重抽"，也需要能看到内容。不论实际是谁运行了 `approve`，记录都写成同一个主体。
- **复现**：`$PY -B -m lab.holdout -h`；`approve` 的调用者与记录内容无关（阅读 `service.py:92-94` 即可确认）。
- **修复**：增加 `show <study> --stage preregistration|closure`，输出不含盐的规范 JSON 和摘要；批准时可选附上 D-006 决定文档的摘要或会话引用。

### R21-S8 · 原验收测试中的席位侧检查是空检查；守护进程没有 holdout 拒绝表
- **位置**：`lab/holdout/tests/test_acceptance.py:59-68`；`lab/daemon/workflow.py:464-473`。
- **场景**：验收测试用 `input.path` / `dev.run` 去探测 holdout 摘要时，卡上根本没有绑定这些摘要，所以拒绝来自"不在卡上"，与 holdout 无关。真正的保护是 `lab/daemon/catalogs.py:14-20` 的两个公开 catalog 白名单。我的 GREEN 测试 `test_seat_visibility` 让卡**绑定** holdout 批次摘要和实例摘要后再探测：`catalogs` 不投影，`dev.run` 拒绝，也不写准入记录，所以隔离成立。但 `input.list` 会把 `card["inputs"]` 原样回显，`input.path` 也会为任何已绑定的摘要返回路径。一旦操作员误把 holdout 摘要写进卡，守护进程不会拦。
- **修复**：用绑定了 holdout 摘要的卡替换原验收测试中的空检查；签发卡时，守护进程可以对照 holdout 的已发布批次摘要做拒绝（由操作员侧注入一个只含摘要的拒绝表，不需要读 L0）。

---

## 3. 可以保留

| 编号 | 性质 | 证据 |
|---|---|---|
| K1 | 承诺 `sha256(32 字节随机盐)` 有隐藏性和绑定性；盐文件 0600，所在目录 0700，`O_NOFOLLOW`、链接数为 1、按属主校验；L0 拒绝 git、云盘、符号链接和不可信的父目录 | `storage.py:20-59,96-124`；原 `test_storage` |
| K2 | 派生闸门：批准绑定对象摘要、`holdout.<action>`、研究和有效期；伪造的、过期的、尚未生效的、属于他研究的、动作不符的、ID 已被占用的批准都被拒；批准在派生中途过期时不发布批次；批准后再改主张、计划或钉住的生成器源码都被拒 | `service.py:81-115,170-174`；GREEN `DerivationGate` 5 项 |
| K3 | 不重抽、确定性：preregister、derive、retire 的每个持久化点（每次 `os.fsync` 和账本的故障注入点）SIGKILL 后重试，派生在每次 fsync 处注入 ENOSPC 后重试，6 个 CLI 进程并发派生，结果都与离线 `derive_batch(plan, salt)` 完全一致；承诺落账之后盐从不改变；重放不追加记录 | GREEN `KillSeries` 3 项、`FaultsAndConcurrency` 2 项 |
| K4 | 盐不进入 WP1 对象和账本，不进 argv、环境变量、stdout；CLI 拒绝时只输出异常类型名；各类拒绝消息（含碰撞消息、盐被篡改后的完整性错误）都不含盐的任何编码 | GREEN `RefusalMessages` 2 项；原验收测试扫描全部文件 |
| K5 | 席位侧：守护进程的输入解析是封闭白名单，holdout 数据对它完全不可达，所以没有成员关系的预言机，也没有可测的时间侧信道 | `catalogs.py:14-59`；GREEN `test_seat_visibility` |
| K6 | `verify` 绑定预登记摘要、承诺开启（仅接受小写 64 位十六进制）和逐项重算出的清单；11 种语义篡改和错误的预登记锚点全部被拒 | GREEN `VerifyRejectsAlterations` 3 项 |
| K7 | 批准时间用墙钟，时钟回拨可使过期的批准重新生效 | `service.py:29-30,113`；属于可信主机的时钟假设 |
| K8 | 没有设置 `RLIMIT_CORE=0`。本机 `ulimit -c` 为 0，`/cores` 为 `root:wheel 0755`，普通进程写不了 core。建议 CLI 启动时顺手设为 0，成本为零 | `__main__.py`；`sysctl kern.coredump=1`，`ulimit -c → 0` |
| K9 | L0 内部有 0644/0755 的条目（账本流、`catalog.sqlite3`、Runner 的 `registered.jsonl`，后者含实例摘要），完全依赖 L0 根目录的 0700；对象目录和盐都是私有的。备份或复制 L0 时要保留根目录权限 | 实测 9 个条目带组/其他位 |
| K10 | 批准有效期没有上限（可到 2^53−1 毫秒）；`count` 没有上限；试点与正式研究只靠各自的盐区分命名空间；没有强制 `default_min_seeds_per_stratum` | `service.py:85`、`derivation.py:69`；都在可信操作员的职责之内 |

---

## 4. 未证实（没有实际复现，不计入上面三档）

- **U1** macOS 上 `os.fsync` 不等于 `F_FULLFSYNC`（`storage.py:156`，账本的 `_replace` 也一样）。断电时，盐是否可能晚于随后写入的预登记落盘？随后 SQLite 的 `fullfsync=ON` 大概率会顺带冲刷驱动器缓存，但这个顺序是偶然成立的。无法做断电测试。
- **U2** APFS 断电后能否留下长度正确、内容全零的 `salt.preparing`（R21-S5 的触发条件）。
- **U3** 如果 holdout L0 放在一个被 bind-mount 进 container 席位的、操作员属主的目录（例如某个工作区）之下，Docker Desktop 的文件共享是否绕过宿主的 0700。`_local_path` 对这种位置不加拒绝。按规则没有运行 Docker。
- **U4** 在 `ulimit -c unlimited` 且 `/cores` 可写的主机上，core 文件中是否含盐（几乎可以肯定含）。为了不写出多 GB 的文件，没有测。
- **U5** 时间侧信道：席位面没有任何代码路径接触 holdout，所以没有可测的对象，也没有做测量。
- **U6** 正式评测（MVP 第 5 步）尚未实现：候选拿到 holdout 实例之后，能否经输出、日志或判分结果把实例内容带回席位侧，不在本次范围内，应在评测接入时单独复审。

---

## 5. 测试清单

| 文件 | GREEN | RED（失败原因） |
|---|---|---|
| `test_secrecy_gate.py` | `DerivationGate`×5、`RefusalMessages`×2 | `test_candidate_in_private_runner_cannot_read_salts`（R21-M3：候选读到 2 份盐）；`test_integrity_errors_do_not_name_holdout_instances`（R21-S4：异常含实例摘要） |
| `test_crash_determinism.py` | `test_preregister_killed_at_every_step`、`test_derive_killed_at_every_step`、`test_retire_killed_at_every_step`、`test_enospc_at_every_fsync_then_retry`、`test_concurrent_cli_derivers_agree`、`test_natural_collision_is_terminal_without_redraw` | `test_collision_follows_spec_salt_epoch_policy`（R21-M1：拒绝记录无纪元）；`test_changed_seed_mapping_is_refused`（R21-M2：改了映射也被接受，批次不同）；`test_orphaned_salt_is_not_rebound_to_another_plan`（R21-S1：同一承诺）；`test_zero_filled_staged_salt_is_not_adopted`（R21-S5：返回全零）；`test_killed_export_leaves_no_salt_copy`（R21-S6：留下 0644 副本） |
| `test_retire_verify.py` | `test_genuine_release_verifies`、`test_semantic_tampering_is_rejected`（12 个子用例）、`test_reveal_needs_its_own_approval` | `test_duplicate_manifest_key_is_rejected`、`test_extra_top_level_fields_are_rejected`（R21-S3）；`test_failed_export_then_expired_approval`（R21-S2：过期后仍导出） |
| `test_seat_visibility.py` | `test_bound_holdout_digests_are_still_unreachable`（真实守护进程 socket） | — |

套件有 RED 项，所以暂不接入 `ci/check.sh`。修复后，RED 项应全部转为 GREEN，再接入 CI。本次复审没有修改 `lab/holdout/` 或其他生产代码，也没有修改 `spec/`。

---

## 6. 复核：`holdout-fix`（c79a58c、5fa9a09）

- **复核方式**：按实现者的提交独立复核，不以 `docs/reports/M2-0b.md` 的结论为依据。每一项都在 `holdout-fix` 上实际运行，修复本身作为新代码再攻击一遍。
- **分支**：`review-holdout-2`，从 `holdout-fix` 切出。本节的测试改动都在这个分支上，没有改任何生产代码。
- **结果**：复审套件现有 40 项，37 项通过，3 项 RED（均为新发现，见 6.3）。`conformance/review-holdout/ci.py` 要求这 3 项按文中记录的方式失败，其余全部通过，实测输出 `37 passed, 3 open RED counterexamples fail as documented`。

### 6.1 逐项判定

| 编号 | 判定 | 依据 |
|---|---|---|
| M1 | **已修复** | 碰撞后进入下一纪元，不需要新批准；用尽全部纪元才终止；`verify` 从第 0 纪元起重放。修订后的两项测试（见 6.2）和 `test_fix_review.EpochReplayForgeries` 都通过。这项测试伪造了 4 种拒绝记录，并尝试把后一纪元冒充为接受纪元，全部被拒 |
| M2 | **已修复** | `derivation_sources` 钉住了 `derivation.py` 和 `lab/dataset/verify.py`。变异测试新增对照：**未改动**的影子副本照常接受计划，改了 `[:6]→[:7]` 的副本被拒，报 `DerivationError: … pinned public inputs or code differ`。残余（可以保留）：发布文件只有源码的 sha256，没有 git 提交号，复核者需要按摘要找到对应的源码 |
| M3 | **已修复（受支持的路径）**，另有两个新问题 | 服务自己的 Runner 句柄不能执行；工厂只接受 `DockerBackend`；`secrets/` 与 `runners/` 互不相交。我原来的 RED 测试在修复后通过，但它是**空检查**：探针只找旧目录名 `holdout-secrets`。已改为同时找 `secrets`，并改测受支持的路径。绕过工厂时，同一 UID 的本地进程仍能读到 L0 中**所有**研究的盐，而事后拒绝只对出事的那个研究生效（N2）。工厂只校验传入的后端参数，不校验它返回的 Runner（N3） |
| S1 | **已修复** | `binding` 文件生效；原 RED 测试通过 |
| S2 | **已修复** | 每次导出到新目标都必须有当时仍有效的批准；`test_every_new_destination_needs_a_live_approval` 通过。残余（可以保留）：首次 `retire` 仍是先写回执、后校验目标路径，但这已不再能绕过批准；目标处已有逐字节相同的 0600 文件时，重放会在没有批准的情况下把它改成 0644，这是为了"link 与 chmod 之间被杀"的情形，可以接受 |
| S3 | **部分修复** | 规范字节、重复键（任意层级）、额外字段、BOM、转义、空白都被拒（`CanonicalBytes` 7 种变体）。但清单比较仍用 Python 的 `==`，JSON 的 `true/false` 与 `1/0` 相等，见 N1 |
| S4 | **已修复** | 原 RED 测试通过，异常消息中不再出现实例摘要 |
| S5 | **已修复** | 暂存文件被丢弃；另加了"不同字节值不少于 8 个"的检查 |
| S6 | **已修复** | 9 个 SIGKILL 点之后都没有遗留的暂存副本 |
| S7 | **已修复** | `show` 输出的 `digest` 就是 `approve --target` 要用的值，等于 `canonical_digest(object)`；输出中不含盐（实测）。主体仍写死为"Claude，依 D-006"，实现者的理由成立，接受 |
| S8 | **部分修复** | 验收测试已改为在卡上绑定 holdout 摘要；守护进程侧的拒绝表没有实现（实现者已说明不在范围内），仍为建议改 |
| K8 | 已处理 | CLI 设置了 `RLIMIT_CORE=0`；Python API 的调用方需要在自己的进程入口设置 |

### 6.2 两项"与规格冲突"的测试：裁定实现者正确

规格原文（`holdout_spec.json` 的 `anti_leakage_requirements`）：
- 五项 `checks` 都是 "…_disjoint" 或防泄漏的筛查；
- 筛查对象 `screen_against_partitions` 只列了四个公开分区；
- `on_collision_action` 为 `reject_batch_and_increment_salt_epoch_before_unblinding`。

DESIGN §6.5 也把"完全重复、作业重编号同构、同父近邻"放在"防泄漏"之下，指的是 dev、试点与正式研究之间的分离。两个席位都没见过的 holdout 抽样共享骨架，不构成泄漏。

我在旧代码上重算了原来的 `COLLIDING_SALT`。它的碰撞只有两对**批内**的 `parent_skeleton`（第 21 与 43 号、第 28 与 39 号成员），与公开分区没有任何碰撞，和实现者的说法一致。因此：
- `test_natural_collision_is_terminal_without_redraw` 断言的是修复**前**的行为，也就是本报告 R21-M1 指出的缺陷本身。这项测试是我写错了。
- `test_collision_follows_spec_salt_epoch_policy` 的意图（按规格进入下一纪元）是对的，但它用的夹具盐不再代表一次碰撞。

两项都已按规格改写，现在都通过：
- **`test_natural_collision_is_terminal_without_redraw`**：用 `max_salt_epochs=1`，夹具盐在测试运行时按确定性顺序搜索，要求第 0 纪元与公开分区碰撞。断言：研究被永久拒绝（`StudyRejected`）；重新批准后仍拒绝；不能用另一份计划重新预登记；不暂存、不登记；不能 `close`。
- **`test_collision_follows_spec_salt_epoch_policy`**：第 0 纪元与公开分区碰撞时，自动进入第 1 纪元。断言：不需要新批准；拒绝记录为 `(0, screen_collision)`；登记的恰好是第 1 纪元的批次。另外用旧的 `COLLIDING_SALT` 断言：只有批内骨架相同的盐，现在在第 0 纪元正常派生。

`ci.py` 中的 `SPEC_CONFLICTS` 随之删除，改为 `KNOWN_RED`，只列 6.3 中尚未修复的三项。

### 6.3 新发现（均已复现，均为建议改；没有新的"必须在正式研究前修"）

**R21-N1 · `verify_release` 接受布尔值冒充 0/1 的清单（S3 的残余）**
- **位置**：`lab/holdout/service.py:399`（`if manifest != doc["manifest"]`）。
- **场景**：把发布文件中清单的 `entries[0].index`、`entries[0].replicate`、`salt_epoch` 由 `0` 改成 `false`，再按规范编码写出。`encode(doc) == raw` 成立，Python 中 `False == 0`，于是 `verify` 通过，并报告真实的批次摘要。可是文件里这份清单的摘要与报告的摘要不同；其他语言的读者会读到布尔值。
- **复现**：RED `test_fix_review.EpochReplayForgeries.test_bool_for_int_manifest_is_rejected`。
- **修复**：改为比较 `canonical_digest(manifest) == canonical_digest(doc["manifest"])`，或比较两者的规范字节。

**R21-N2 · 不隔离的运行能读到 L0 中所有研究的盐，却只让本研究失效**
- **位置**：`service.py:118-130`（`_check_isolation` 只检查本研究的 Runner）；`storage.py:86-107`（所有研究的盐都在同一个 L0 的 `secrets/` 下）。
- **场景**：有人绕过 `Holdout.runner()`，直接用 `Runner(holdout.runner_path("A"))` 跑候选。目前 MVP 的 `holdout_eval` 就是绕过工厂直接构造 Runner 的，只是显式传了 `DockerBackend`。一旦某次改动漏传后端，就会用默认的本地后端。此时候选以操作员 UID 运行，读到 A 和 B 两个研究的盐。之后 A 的 `derive` / `runner()` 会拒绝（`HoldoutIntegrityError`），但 B 照常派生、评测、退役，没有任何记录表明 B 的盐已经泄露。
- **复现**：RED `test_fix_review.IsolationAcrossStudies.test_unisolated_run_poisons_every_study_in_the_l0`。测试的前提断言证实 B 的盐确实被读出。
- **修复**：二选一。(a) 每个研究用独立的 L0；(b) 把隔离检查扩大到整个 L0：任何一个 `runners/*` 中有非 Docker 的 attempt，所有研究都拒绝。同时建议把 MVP 改为通过 `holdout.runner(...)` 获取 Runner（M2-0b 文末的建议 1），使工厂成为唯一入口。

**R21-N3 · `Holdout.runner()` 校验的是参数，不是它返回的 Runner**
- **位置**：`service.py:108-116`。只检查 `type(backend) is DockerBackend`，然后用 `runner_class(root, backend=backend)` 构造，构造后没有检查 `runner.backend`。
- **场景**：MVP 计划把 `runner_class=ScheduledRunner` 传进来。只要某个 Runner 子类在 `__init__` 中换掉后端（或设置了默认后端），工厂就会交出一个本地后端的 Runner，而构造时的隔离检查此刻还看不到任何 attempt，所以照样通过。
- **复现**：RED `test_fix_review.FactoryReturnsIsolatedRunner.test_runner_class_cannot_swap_the_backend`。
- **修复**：构造后断言 `type(runner.backend) is DockerBackend` 并且 `runner.backend is backend`。

### 6.4 复核中检查过、成立的性质（GREEN，`test_fix_review.py`）
- **纪元盐** `E(e)`：64 个纪元两两不同，既不等于 S，也不等于承诺值的原像；纪元号只接受 `int`（`True`、`1.0`、`"0"`、负数、越界值都被拒）；盐必须恰为 32 字节的 `bytes`。
- **`max_salt_epochs`**：
  - 取值只能是 1..64 的 `int`，`0`、`65`、`True`、`2.0`、`"8"` 都被拒；
  - 这个值进入冻结计划的摘要，同一个盐在 `max_salt_epochs` 为 1 和为 8 时派生出不同的批次，所以它参与承诺，不是装饰；
  - 只有用尽全部纪元才终止，研究不能换一份计划重新预登记。
- **纪元重放无法伪造**：改拒绝原因、增减签名种类、加字段、隐去某个被拒纪元、把后一纪元冒充为接受纪元，全部被拒。`derive_batch` 是确定性的，接受哪个纪元不由操作员选择。
- **规范字节**：尾随换行、前导空格、缩进、键乱序、`\/` 转义、嵌套重复键、BOM，全部被拒；返回的 `release_sha256` 等于文件的 sha256。
- **导出批准**：批准过期后，导出到原目标的逐字节重放照常成功；导出到新目标（包括另一个目录）则被拒。`holdout-exports` 只记录了实际发生的那一次导出。

### 6.5 未证实（补充）
- **U7**：事后检查依据 Runner 记录的 `type(backend).__name__`。一个恰好也叫 `DockerBackend` 的类可以冒名；不隔离的候选也能以操作员身份改写它旁边的 Runner 账本，抹掉 attempt 记录。两者都需要可信代码出错，或者已经处在不隔离的状态，所以没有写测试。
- **U8**：没有运行实现者的 Docker 探针（`lab/holdout/tests/test_isolation.py::DockerProbe`），以免在长时间判分任务运行期间增加 Docker 负载。M3 在 Docker 下的结论，引用的是实现者的实测，没有独立复现。

## 7. N1–N3 的修复（2026-11-27，Claude）
- **N1**：`verify_release` 改为比较重算 manifest 与发布 manifest 的规范编码（JCS 字节），JSON 的 `true/false` 不再能顶替 `1/0`。
- **N2**：隔离检查从"本研究的 Runner L0"扩大到同一 holdout 权限目录下的**全部** Runner L0。只要有任何一个 Runner 曾在非隔离后端执行过代码，所有研究的 `derive` 和 `runner()` 都一律拒绝，因为该目录下的每份盐都必须视为已泄露。MVP 每个研究使用独立的根目录，评测只通过 `Holdout.runner()` 进行。
- **N3**：`Holdout.runner()` 在构造之后检查返回的 Runner 实际使用的后端，必须正是传入的那个 `DockerBackend` 实例。`runner_class` 不能把后端换掉。
- 复审者为这三项写的反例测试现在全部通过，`ci.py` 中的 `KNOWN_RED` 已清空。
- 仍未解决的问题（建议改，不阻塞 MVP）：S3 中 bool/int 以外的部分已全部修复；S8 的守护进程侧 holdout 拒绝名单尚未实现（`lab/daemon`）；"类名相同的冒牌 `DockerBackend`"和"本地候选清理自己旁边的账本"两项仍属未证实。
