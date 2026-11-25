# WP12b Report — BGA 解码器可达性缺口分析与可选扩展

- **Branch / Worktree**: `wp12b-reach` (`/Users/hihi/Projects/Search/sapper-lab-wt/wp12b-reach`，基于 `main` `39ac553`)
- **Owned Paths**: `solvers/bga/`、`docs/reports/WP12b.md`
- **背景（A6）**：Claude 独立探针（`conformance/claude-probes/wp12_bga_vs_opt.py`）对照 `tiny-v1.1` 已证最优解发现，6 例中有 4 例达到最优，唯独 **`odd-pair` 得 10（最优 9）**、**`buffer-detour` 得 8（最优 7）**，且 3 个种子结果完全一致。
- **全染色体穷举证实**：对 `odd-pair`（共 6 条合法染色体）和 `buffer-detour`（共 6 条合法染色体）全量穷举调用默认 `FlexibleDecoder`，最小可达目标值严格分别为 **`10`** 与 **`8`**——证实缺口完全源于**解码器可达解空间**，而非 GA 搜索不足。

---

## 1. 最优见证 vs BGA 最好解逐条对比

### 1.1 `buffer-detour`（`OPT = 7`, BGA 默认 = `8`, 差 `+1` tick）

- **实例结构**：`J1` (`q=1`: `M1(1) -> M2(1)`)、`J2` (`q=1`: `M2(1) -> M1(1)`)，无批机；搬运矩阵**非度量（违反三角不等式）**：
  - `tt[M0, M1] = 1`, `tt[M0, M2] = 1`, **`tt[M1, M2] = tt[M2, M1] = 3`**（直达 `3` 严格大于经公共缓冲绕行 `M2 -> M0 -> M1 = 1 + 1 = 2`）。
- **逐时间步对比**：

| 时段 | 已证最优见证（`OPT = 7`） | BGA 默认解码器（`8`，染色体 `(0, 1, 1, 0)`） | 差异原因 |
|---|---|---|---|
| `[0, 1]` | `J1: M0 -> M1`（`J1.1` `[1,2]`） | `J1: M0 -> M1`（`J1.1` `[1,2]`） | 相同 |
| `[1, 2]` | `J2: M0 -> M2`（`J2.1` `[2,3]`） | `J2: M0 -> M2`（`J2.1` `[2,3]`） | 相同 |
| `[2, 3]` | `unblock J1: M1 -> M0`（释放 `M1`） | `unblock J1: M1 -> M0`（释放 `M1`） | 相同 |
| `[3, 4]` | **`unblock J2: M2 -> M0`（主动经 `M0` 绕行，`M1` 此时已空！）** | `route J2: M2 -> M1`（`[3, 6]`，耗时 `3` ticks） | **核心差异**：默认解码器见 `M1` 空闲即直发 `M2 -> M1`（3 ticks）；最优见证主动做非阻塞 `unblock` 绕行 `M2 -> M0 -> M1`（仅 `1 + 1 = 2` ticks） |
| `[4, 5]` | `route J1: M0 -> M2`（`J1.2` `[5,6]`） | *(仍在 `J2: M2 -> M1` 搬运中)* | — |
| `[5, 6]` | `route J2: M0 -> M1`（`J2.2` `[6,7]`） | *(仍在 `J2: M2 -> M1` 搬运中)* | — |
| `[6, 8]` | **完工 = `7`** | `J2.2` `[6,7]`；`route J1: M0 -> M2` `[6,7]`，`J1.2` `[7,8]` → **完工 = `8`** | 多耗 `+1` tick |

### 1.2 `odd-pair`（`OPT = 9`, BGA 默认 = `10`, 差 `+1` tick）

- **实例结构**：`J1` (`q=1`: `M1(1) -> M2(3)`)、`J2` (`q=2`: `M1(1) -> M2(2)`)，`M2` 为 `cross, c=4` 批机，矩阵全 `1`，`per_trip / unload=none`。合批 `B0={J1.2, J2.2}` 实管数 `1+2=3`（奇数），必须补 1 个虚拟配平件 `V0`（`SUPPLY -> M2`，耗时 `1`）。
- **逐时间步对比**：

| 时段 | 已证最优见证（`OPT = 9`） | BGA 默认解码器（`10`，染色体 `(0, 0, 1, 1)`） | 差异原因 |
|---|---|---|---|
| `[0, 1]` | `route J1: M0 -> M1`（`J1.1` `[1,2]`） | `route J1: M0 -> M1`（`J1.1` `[1,2]`） | 相同 |
| `[1, 2]` | **`balance_in V0: SUPPLY -> M2`（在 `J1.1` 加工期利用机械臂空闲预装！）** | **机械臂空闲等待 `J1.1` 完工** | **核心差异**：最优见证在首位实作业进批前把 `V0` 填进 `[1,2]` 机械臂空窗，完全隐藏 `V0` 搬运耗时 |
| `[2, 3]` | `route J1: M1 -> M2`（`J1.2`） | `route J1: M1 -> M2`（`J1.2`） | 相同 |
| `[3, 4]` | `route J2: M0 -> M1`（`J2.1` `[4,5]`） | **`balance_in V1: SUPPLY -> M2`（推迟 `J2.1` +1 tick）** | 默认解码器在首实成员到批机后才装 `V1` |
| `[4, 6]` | `J2.1` `[4,5]`；`route J2: M1 -> M2` `[5,6]` | `route J2: M0 -> M1` `[4,5]`；`J2.1` `[5,6]` | 整条关键路径右移 `+1` tick |
| `[6, 10]` | `B0` `[6,9]` → **完工 = `9`** | `route J2: M1 -> M2` `[6,7]`；`B1` `[7,10]` → **完工 = `10`** | 多耗 `+1` tick |

---

## 2. 缺口归类判定（引用 Ding et al. 2024 原文证据）

两处缺口均属于 **类型 (a)：论文自身编码与 Algorithm 1 解码规则的固有结构限制**（其中 `odd-pair` 叠加了论文 Algorithm 1 Line 3 对虚拟件入队位置欠规约的细微点，下文如实说明）：

1. **`buffer-detour` → 严格属于 (a)（论文 Algorithm 1 固有规则限制）**：
   - **论文依据**：Ding et al. (2024) **§4.3 (p. 339, 第 2 段) 与 Algorithm 1 Lines 6–15 (p. 339)**，以及 §3.4 Eq. (4)–(5) (p. 338)、§6 item (2) (p. 348)。
   - Algorithm 1 明确规定：
     - **Line 6–7**：`If M_k is available and O^T_ij is feasible` → 直接指派机械臂执行直达搬运 `O^T_ij`；
     - **Line 14–15**：**仅在 `Else`（即 `M_k` 被占用、出现零缓冲阻塞矛盾）分支**才插入额外的回公共缓冲搬运（`For each job occupying M_k, add extra (O^T, O^P) to the queue to transport the job to the buffer`）。
   - 论文解码器**从不**在目标机空闲时发起非阻塞的 `src -> M0 -> dst` 绕行，即便搬运矩阵违反三角不等式（而在论文 §5.1 的 `U[0.3, 0.7]` 与 Appendix A Table A.1 中，三角违例确实真实存在）。
2. **`odd-pair` → 根因属于 (a)（论文 §4.2 编码与 Algorithm 1 Line 3 限制 + 欠规约）**：
   - **论文依据**：Ding et al. (2024) **§4.2 (p. 339)**、**Algorithm 1 Line 3 (p. 339)** 与 **Appendix A Table A.2 (p. 349)**。
   - **证据链**：
     1. **编码不包含虚拟件（§4.2, p. 339）**：染色体只编码真实作业的工序搬运序，GA 无法独立演化虚拟配平件 `J` 在机械臂搬运序列中的位置；
     2. **Algorithm 1 Line 3 未定义队列插入点与空闲预装（p. 339）**：Line 3 只写 `"For each batch b with an odd total quantity, add a virtual J with q = 1, which only includes one processing operation on M_m in batch b"`，未规定把该虚拟件插在队列何处，也未引入机械臂空闲窗口回填机制；
     3. **Appendix A Table A.2 (p. 349) 证实原作者未做早期空窗预装**：Table A.2 中 `J1.11` 在 `M1` 加工 `[12.4, 15.4]`（机械臂整整空闲 30 ticks 且 `M8` 从 `t=0` 起一直空闲），`J1.12` 在 `[15.4, 15.7]` 回到 `M0`，随后 `J1.13` 在 `M8` 的完工时刻是 **`CP_{1,13} = 33.5`**（`= 15.7 + 3×0.7 + 1×0.7 + 15.0`，总完工 **`76.0 min`**）。若原作者允许将虚拟 `J2` 预装到任意更早的机械臂空闲窗口（如 `[0.3, 1.0]` 或 `[12.4, 13.1]`），`CP_{1,13}` 会是 `32.8`，总完工为 **`75.3 min` (`753` ticks)**，与 Table A.2 矛盾。
     4. **细微说明（如实披露）**：在所有与 Appendix A（`760`）一致的“紧邻批成员绑定”插法中，把虚拟件插在批首实成员**紧前**（而非紧后，WP12 默认实现采用了紧后）恰好能在 `odd-pair` 上借 `[1, 2]` 空窗得到 `9`；但只要机械臂空窗出现在某趟中间搬运之前（如 Appendix A 本身），**任何绑定在批成员位置的固定插法仍无法到达真正最优解**。

因此，按 `agy-batch3.md` §3 原则：**完整保留 WP12 论文忠实版（`decoder="faithful"`）作为默认，确保复现实验与 WP12 合入基线逐字节一致；另增显式开关 `params.decoder = "extended"`（默认关闭），仅用于 M1 对照分析。**

---

## 3. 代码改动说明（`solvers/bga/`）

- [`solvers/bga/decoder.py`](../../solvers/bga/decoder.py)：
  - 新增 `DECODER_MODES = ("faithful", "extended")`，`FlexibleDecoder(problem, mode="faithful")` 默认 `"faithful"`（执行路径与 WP12 `a2a4767` 完全一致，零额外开销、零 ID/顺序改动）。
  - `"extended"` 模式启用两项严格遵守 `ding-m0` v3.1.1 规范的可达性扩展：
    1. **非阻塞缓冲绕行（`maybe_buffer_detour`）**：当 `o_idx > 0`、`src != M0`、`dst != M0`、`src != dst` 且 `t_dur(src, M0, q) + t_dur(M0, dst, q) < t_dur(src, dst, q)`（同时适配 `per_trip` 与 `per_unit_at_batch`）时，先发合法 `unblock(src -> M0)` 再 `route(M0 -> dst)`；
    2. **虚拟 `balance_in` 机械臂空窗预装（`find_past_robot_gap` + 首成员前空窗预装）**：维护有序机械臂占用区间 `robot_busy`，在批机上批已释放之后（`>= batch_free[dst]`），优先把虚拟件 `balance_in` 回填至不阻塞任何既有搬运的最早历史空窗，或紧邻首实成员出发前的机械臂空闲时段；同时按 `(start, end, id)` 排序输出 `transports`。
- [`solvers/bga/bga.py`](../../solvers/bga/bga.py)、[`solvers/bga/__init__.py`](../../solvers/bga/__init__.py)、[`solvers/bga/cli.py`](../../solvers/bga/cli.py)：
  - `BGAConfig` 新增 `decoder: str = "faithful"`，`from_params` 校验 `decoder in ("faithful", "extended")` 并拒绝非法值；仅当 `decoder != "faithful"` 时在 `progress.jsonl` 的 `start` 事件追加 `"decoder"` 字段。
- [`solvers/bga/tests/test_bga.py`](../../solvers/bga/tests/test_bga.py)：
  - 新增 4 项回归与模糊测试（总计 **25 项测试**），涵盖 `tiny-v1.1` 全 6 例、Appendix A `760` vs `753`、12×5=60 次随机非度量多批实例全 4 种规则组合模糊校验（全部经黑盒 `ding_m0_ref.judge()` 验为 `valid`）及非法模式拒收。

---

## 4. 小批验收与实测结果

### 4.1 `tiny-v1.1` 全部 6 例对照（`pop_size=40, max_iter=100, seeds=[1, 2, 3]`，全候选黑盒 `ding_m0_ref.judge`）

共产出 `36` 份忠实版候选 + `36` 份扩展版候选，**72/72 全部判为 `valid`、`objective_matches_claim == True`，零例低于已证最优值**：

| `tiny-v1.1` 实例 | 已证 OPT | `faithful`（默认）3 种子 | `faithful` 最好值 (差) | `extended` 3 种子 | `extended` 最好值 (差) | 有效候选（忠实 / 扩展） |
|---|---:|---|---:|---|---:|---:|
| **`odd-pair`** | **9** | `[10, 10, 10]` | `10` (`+1`) | **`[9, 9, 9]`** | **`9` (`0`)** | `3/3` / `3/3` |
| **`buffer-detour`** | **7** | `[8, 8, 8]` | `8` (`+1`) | **`[7, 7, 7]`** | **`7` (`0`)** | `5/5` / `5/5` |
| `same-machine` | **7** | `[7, 7, 7]` | `7` (`0`) | `[7, 7, 7]` | `7` (`0`) | `8/8` / `8/8` |
| `four-ops` | **7** | `[7, 7, 7]` | `7` (`0`) | `[7, 7, 7]` | `7` (`0`) | `6/6` / `6/6` |
| `circle-unload` | **14** | `[14, 14, 14]` | `14` (`0`) | `[14, 14, 14]` | `14` (`0`) | `6/6` / `6/6` |
| `batch-window` | **9** | `[9, 9, 9]` | `9` (`0`) | `[9, 9, 9]` | `9` (`0`) | `8/8` / `8/8` |

- **Appendix A (`appendix-a-units`) 附加对照**：`faithful` 严格保持 **`760`**（对齐 Ding 2024 Table A.2 `76.0 min`）；`extended` 合法利用早期机械臂空窗预装虚拟管 `V1` 降至 **`753`**（`75.3 min`，黑盒 `judge()` 判为 `valid`）。

### 4.2 3 个 WP11 生成实例：默认版逐字节回归校验（vs `main` WP12 `a2a4767`）+ 扩展版对照

参数：`pop_size=40, max_iter=100, wall_seconds=60, seeds=[101, 202, 303]`，规则 `appendix-a-units`（`per_unit_at_batch / none`），子进程 `python -B -S -m solvers.bga` 实跑对比：

| WP11 实例 | 三角违例对数 | 默认版 vs `main` 逐字节一致（全部候选文件） | 默认版最好值 (`s101/202/303`) | `extended` 最好值 (`s101/202/303`) | `extended` 相对默认差值 | 有效候选（默认 / 扩展） |
|---|---:|:---:|---|---|---|---:|
| `n6_m3_L1_s0` | 0 | **3/3 种子 100% 逐字节一致**（54/54 候选 SHA-256 相等） | `473 / 473 / 473` | **`458 / 461 / 458`** | `-15 / -12 / -15` | `54/54` / `52/52` |
| `n6_m6_L1_s0` | 0 | **3/3 种子 100% 逐字节一致**（113/113 候选 SHA-256 相等） | `777 / 830 / 757` | `826 / 859 / 739` | `+49 / +29 / -18` | `113/113` / `106/106` |
| `n6_m3_L2_s0` | 1 | **3/3 种子 100% 逐字节一致**（64/64 候选 SHA-256 相等） | `705 / 697 / 703` | `697 / 706 / 700` | `-8 / +9 / -3` | `64/64` / `71/71` |

> 说明（对 `n6_m6_L1_s0` 种子波动的核查）：固定同一染色体复测显示 `extended` 并未劣于 `faithful`（`faithful` 种子 101 最优染色体两解码器均得 `777`；`extended` 种子 101 最优染色体 `faithful=827` vs `extended=826`）。在 100 代有限预算下，解码器微调适应度景观会改变锦标赛/MSX 演化轨迹，因而单一种子有正负波动（种子 303 将全局最好值从 `757` 压到 `739`），正式比较仍须依赖 M1 多种子统计检验。

### 4.3 独立性与 CI 校验命令

| # | 命令 | 退出码 | 结果 |
|---|---|---:|---|
| 1 | `! grep -rn "ding_m0_ref" solvers/bga/{__init__,__main__,model,decoder,bga,cli}.py` | `0` | 求解器运行时零裁判依赖 |
| 2 | `/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python -I -S -c 'import sys; sys.path.insert(0, "."); import solvers.bga, solvers.bga.cli; print("STDLIB_IMPORT_OK", solvers.bga.DECODER_MODES)'` | `0` | 纯标准库导入通过 |
| 3 | `/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python -B -m unittest discover -s solvers/bga/tests -v` | `0` | **25/25 OK**（`1.088 s`） |
| 4 | `PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python ci/check.sh` | `0` | 全 5 步通过（见提交前独立干净复跑） |

---

## 5. 已知限制与下一步建议

1. **仍有未覆盖的理论全局最优结构**：`extended` 仅针对 `odd-pair`（虚拟配平件空窗预装）与 `buffer-detour`（单跳经 `M0` 非度量绕行）两类已实证缺口；尚未覆盖“多跳经空闲离散机绕行”“主动拆批而非相邻逆向满批”或“机械臂主动插入等待以错峰释放某台关键离散机”等更一般的可达性扩展（如需研究，应在 M1 单独预登记为新算法变体）。
2. **M1 实验纪律**：论文复现矩阵必须固定使用默认 `decoder="faithful"`；`decoder="extended"` 仅作为 M1 对照组在配对种子下评估其边际收益（并与 CP-SAT 精确上界对照）。
