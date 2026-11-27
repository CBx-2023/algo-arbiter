# algo-arbiter

**让 LLM 智能体做算法研发，并用一条独立的裁判链证明它真的做出了改进。**

智能体在容器里改写求解器代码。规则、预算和秘密测试集（holdout）都由它碰不到的一方掌管：Runner 封存每次运行，裁判签名判分，研究结束后公开种子供任何人复核。第一个问题包是 Ding et al. (2024) 的生物制造三重约束流水车间调度（FSP-BPM&LB&T），比较对象是论文的 BGA 算法。编排思想来自 [sapper](https://github.com/N1nEmAn/sapper-v2)，它以子模块形式接入。

## 成就：智能体改写的 BGA 在秘密测试集上显著优于原版

**mvp-real-5**（2026-11-27）：席位由开源的 [pi coding agent](https://github.com/earendil-works/pi) 驱动 DeepSeek `deepseek-flash`。它用 **8 轮、28 秒、55,463 token**（花费几美分）读懂并改写了 BGA：

- 对锦标赛选出的个体池去重，避免同一精英个体的多份副本互相交叉；
- 局部搜索只作用于前 `pop_size` 个个体。

冻结的候选与原版 BGA 在**它从未见过**的 holdout 上配对比较：9 个实例（n=10），每个跑 3 个种子，入口、参数和预算完全相同。

| 计分对 | 候选胜 / 负 / 平 | Δ 中位数（makespan，越小越好） | 精确单侧 p（实例内符号秩翻转） | infra 故障 |
|---:|:---:|---:|---:|---:|
| 27 | **20 / 7 / 0** | **−19 tick** | **≈ 0.0064** | 0 |

全程（预登记 → 席位开发 → 验收 → 派生 holdout → 54 个 Docker 运行 → 判定 → 公开复核）用时 **9 分钟**。结论经过独立复核：

- 公开文件可离线复核，重新派生出的是同一批 holdout 实例；
- p 值由另一份独立实现逐位重算一致；
- 54 个签名判定全部通过验签；
- 席位一侧的文件中，找不到任何 holdout 摘要或种子。

**这个结论必须和全部研究一起看**。每次研究都是新的会话、新的候选、新的 holdout，并且各自预登记。

| 研究 | 席位 | 结论 | 胜 / 负 | p | 说明 |
|---|---|---|---|---|---|
| real-1 | lite | 无法判定 | 0 / 0（23 平） | 1.0 | 自写的极简智能体只读不改；随后换成 pi |
| real-2 | pi | 无法判定 | 13 / 7 | 0.28 | 7 对受 Docker 故障影响 |
| real-3 | pi | 没有候选 | — | — | 模型回复纯文字后 pi 就退出了；随后加了续跑 |
| real-4 | pi | 无法判定 | 18 / 6 | 0.0063 | 3 对受 Docker 故障影响（规则从严，不放宽） |
| **real-5** | pi | **支持** | **20 / 7** | **0.0064** | 27 对全部计分 |

把 5 次研究都算上，用最保守的 Bonferroni 校正仍有 0.0064 × 5 = 0.032 < 0.05。主张的范围仅限于：在这个问题族（n=10，规则 `ding-m0-per-unit-at-batch-none`）和论文参数下，**这一版**智能体改写的代码优于原版 BGA。它不说明"智能体总能改进"。逐次报告见 `docs/reports/MVP-real-{1..5}.md`。

## 快速上手
前提：macOS 或 Linux，**Python ≥ 3.10**（CI 用 3.12），**Docker 正在运行**。

```sh
git clone https://github.com/CBx-2023/algo-arbiter.git && cd algo-arbiter
git submodule update --init deps/sapper
python3.12 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
bin/lab doctor                                   # 逐项检查 Python、依赖、子模块、Docker
PY=.venv/bin/python ci/check.sh                  # 完整 CI，约 15 分钟
```

**一条命令跑一次研究**。先准备 Docker 镜像，只需一次（见下文"Docker 与镜像"）：

```sh
bin/lab images build        # 构建两个镜像，并按 Docker 的 CPU（aarch64 或 x86_64）准备席位依赖包
bin/lab images check        # 检查是否就绪；有问题会写明该执行哪条命令
bin/lab mvp run --fake      # 脚本化的假模型驱动真实的 pi，1–3 分钟，不花钱；已纳入 CI
bin/lab mvp run --real      # pi + DeepSeek，经网关计量（key 放在 ~/.sapper-lab/secrets/deepseek.key）
bin/lab mvp verify --release <公开文件> --preregistration <报告里的预登记摘要>   # 任何人都能离线复核
```

每次研究的全部数据放在 `~/.sapper-lab/mvp/<study>/`（权限 0700，不进 git），报告在其中的 `report/report.md`。中途被打断，用同一个 `--study <id>` 重跑即可续跑：不会重新抽样，不会重复判分，也不会重复花 token。

## 设计思路
1. **难点不在"让 AI 写算法"，而在"凭什么信它更好"。** 智能体很容易自己评自己、对看得见的测试过拟合、只挑好结果来报。所以整个系统围绕**可信的裁判链**来设计，而不是围绕智能体。
2. **选手和裁判彻底分开。** 席位是不受信任的一方：它关在容器里，网络只通向计量网关；它看不到 holdout，碰不到账本，也不能给自己打分。Runner、裁判和操作员是受信任的一方，席位只能通过受限的动词（领卡、`dev.run`、冻结、交付）和它们打交道。
3. **先定规则，再看数据。** 研究文件（主张、比较对象、判定规则、预算）事先写定，它的摘要绑定进 holdout 种子的承诺值。候选冻结并通过验收之后，才允许派生 holdout。研究结束后公开种子，任何人都能离线复核"考题确实是事先定好的那一批"。
4. **一切都是证据。** 账本内容寻址并带哈希链；每次运行的配置、预算和截止时间都封存；判定带签名，只能通过生产入口产生。任意时刻被 SIGKILL 都能续跑，而且结果相同：不重新抽样，不重复判分，批准也不会换参数重发。
5. **结果如实发布，规则绝不事后放宽。** 负结果、"无法判定"、"没有候选"都照样发布。规则从严：只要有一对的 infra 故障没有消除，结论就是"无法判定"。real-4 的 p 值已经很低，但仍按规则判为无法判定。汇报任何结论时，都把全部研究一并列出。
6. **出了问题修系统，不改结论。**
   - real-1 的极简智能体只读不改，于是换成 pi；
   - real-3 的模型回复纯文字后 pi 就退出了，于是加了同一会话续跑；
   - Docker 抖动时，研究中途重建了镜像，于是改为镜像只解析一次、只读请求有界重试、降低评测并发。

   每一处修复都记成决策（`docs/design/decisions.md`，D-001 到 D-019），但对应那次研究的结论原样保留。
7. **先小批验证，再放大。** 不花钱的 fake 模式驱动真实的 pi、网关、守护进程和 Docker，走完整条链路，并纳入 CI。每次合并之前，都在合入后的目录上跑完整 CI（约 250 个冻结文件的逐字节校验、全部单元测试、Docker 端到端测试）。独立复审发现的问题（例如 holdout 复审 R21 的 3 项必须改、8 项建议改）都固化成对抗测试。
8. **智能体可以替换，裁判一行不改。** 席位的"大脑"从自写的极简循环换成开源的 pi，裁判链没有任何改动。token 在网关处逐笔预留、结算，并有硬性上限。模型 key 永远不出网关，智能体只拿到对这一张卡有效的短期令牌。
9. **多智能体协作，但复核独立。**
   - 一个主导者负责规划、验收和独立复核，实现交给其他智能体（Codex、agy、Opus 子代理），各自在独立的 worktree 里工作；
   - 复审者只拿到代码和威胁模型，不拿主导者的结论，避免先入为主；
   - 每一次交付都由主导者在合入后的目录上独立复验后才合并。

## Docker 与镜像
运行时不拉取任何外部镜像，只用本仓库构建的两个镜像。它们的基础镜像都按摘要固定，并且都是多架构 index，Apple Silicon 和 Intel / AMD 主机都能用：

| 镜像 | Dockerfile | 内容 | 用途 |
|---|---|---|---|
| `sapper-lab-solver:v1` | `sandbox/Dockerfile` | Python 3.12，去掉 setuid，非 root 用户 10001 | 求解器沙箱；网关、守护进程控制端和假上游也用它 |
| `sapper-lab-pi-seat:v1` | `ops/seat/pi/Dockerfile` | Node 22 + pi 1.5.2（`npm ci` 按锁文件安装）+ `seat` 命令，以席位用户运行 | pi 席位 |

```sh
bin/lab images build          # 显式构建（有缓存时很快）；另外在 ~/.sapper-lab/linux-deps 准备席位依赖包
bin/lab images check          # 输出镜像 ID、基础镜像摘要、架构与依赖包状态；没就绪时退出码为 1
bin/lab images deps --force   # 换了机器架构时，重建席位依赖包
```

镜像缺失时，第一次运行会自动构建；但研究进行中**绝不**重建镜像（D-015）：镜像 ID 在进程内只解析一次，同一次研究始终用同一个镜像。

**运行时创建的容器**都由代码通过 Docker API 按需创建，用完即删，不是常驻服务：
- **求解器容器**：每个 `dev.run`、每个评测 run 一个。
  - 只挂载 `/input`（只读）、`/solver`（只读）和 `/output`；
  - 无网络，根文件系统只读，去掉全部 capabilities，开启 `no-new-privileges`；
  - 限制进程数、内存、CPU 和单文件大小；
  - 带标签 `sapper_lab.managed=true`。
- **席位容器组**：每次研究一组，包括 pi 席位、网关、守护进程控制端。
  - 席位接在内部网络上，只能访问网关；网关是唯一能连到 DeepSeek 的容器，key 只挂载进网关；
  - 每次研究的 D3 L0 放在卷 `sapper-lab-mvp-<study>-<id>-l0` 中；
  - 全局 token 账本放在卷 `sapper-lab-d010-model-budget`。**不要删除这个卷**：它是全部真实花费的权威记录。

**为什么没有 docker-compose**：容器数量和参数是每次运行动态决定的，隔离参数也由代码精确控制，compose 那种"拉起一组常驻服务"的模式不适用。操作员（`bin/lab`）直接在宿主机上运行。**不要**把操作员也放进容器再挂载 `docker.sock`：那样等于把宿主机的 root 权限交给了容器。

**清理残留**：被中断的运行偶尔会留下容器。研究完成后可以这样清理：

```sh
docker ps -a --filter label=sapper_lab.managed=true          # 列出本项目创建的容器
docker rm $(docker ps -aq --filter label=sapper_lab.managed=true --filter status=exited --filter status=created)
```

## 架构
```
 不受信任                                 受信任（操作员一侧）
┌────────────────────────┐   短期令牌   ┌─────────────────────────┐  key   ┌───────────┐
│ 席位容器（内部网络）     │ ──────────▶ │ 网关：白名单、预留/结算  │ ─────▶ │ DeepSeek  │
│  pi coding agent        │  seat 动词  │       硬性 token 上限     │        └───────────┘
│  /work = 求解器源码      │ ──socket──▶ │ D3 守护进程：卡、预算、   │
│  read/edit/bash/…       │             │   dev.run、冻结、验收     │
└────────────────────────┘             ├─────────────────────────┤
                                        │ Runner：封存配置、截止时间 │──▶ 求解器容器（只挂载
                                        │ 裁判：签名判定、择优       │     /input /solver /output）
                                        │ holdout：盐值承诺、批准后  │
                                        │   派生、研究后公开         │
                                        │ 账本：内容寻址 + 哈希链    │
                                        └─────────────────────────┘
```

## 状态与已知限制
- **已完成**：
  - M0 本地闭环，已签字；
  - M1 问题包、生成器、精确求解器、基线、Fig.8 数字化、D3 席位接入；其中复现趋势 M1-11 还在判定中；
  - **MVP-0.1**（标签 `mvp-0.1`）：一条命令跑完整研究。
- **限制**：
  - 目前只有一个问题、一个比较对象；一次只跑一个席位，只在本机运行；
  - 每次研究只有 27 对，统计功效有限；
  - 席位会话最长约 13 分钟，受网关令牌的 15 分钟窗口限制；
  - 大账本的读取性能尚未优化，规模更大的研究需要先解决；
  - Docker Desktop 偶尔会抖动：已大幅缓解，但仍可能让某次研究判为"无法判定"。
- 所有决定及其依据见 `docs/design/decisions.md`；设计总纲见 `docs/design/DESIGN-v1.0.md`；MVP 规格见 `docs/design/MVP.md`。

## 目录
| 路径 | 内容 |
|---|---|
| `spec/` | **冻结基线** v3.1.1（规范、schema、参考判定器、判定样例、协议向量、签字清单 `FREEZE.sha256`） |
| `lab/` | 生产组件：`images`（镜像与席位依赖包）、`ledger`（账本）、`sandbox`（Docker 沙箱）、`runner`、`referee`（裁判）、`holdout`、`daemon`（D3 席位守护进程）、`gateway`（模型网关）、`agents/lite`、`mvp`（研究编排）、`compare`、`notes`、`dataset`、`cli`（`bin/lab`）、`m0` |
| `ops/seat/` | 容器席位：pi 席位镜像与 `seat` 命令（`pi/`）、容器编排、操作员工具 |
| `packages/scheduling/` | 问题包：数据集发布、参考值、下界、生成器、holdout 规格、论文衍生数据（`derived/`） |
| `solvers/` | BGA（论文忠实版解码器为默认）与基线求解器 |
| `conformance/` | 独立实现与对拍：一致性探针、枚举器、CP-SAT、MIP、各轮独立复审的对抗测试 |
| `experiments/` | 小批试运行与复现实验 |
| `docs/` | 设计（`design/`）、讨论与复审（`discussion/`）、报告（`reports/`）、任务派发（`tasks/`） |
| `deps/sapper` | sapper 子模块（固定提交） |

## 与 sapper 的关系
不在 sapper 源码上二次开发。sapper 以**子模块**形式按固定版本接入：它的证据图（Store）由 `lab/notes` 幂等地写入裁判回执的投影，只包含身份与摘要。详见 `docs/design/DESIGN-v1.0.md` §9。

## 数据来源与版权
本仓库**不包含**论文 PDF 和页面图片（出版方声明保留包括 AI 训练在内的全部权利）。请自行获取原文：Ding X. et al., *Modeling and scheduling a triply-constrained flow shop in biomanufacturing systems*, Journal of Manufacturing Systems 76 (2024) 333–350, doi:10.1016/j.jmsy.2024.08.007。

下列数据由论文内容整理而来，**仅用于复核与复现**，论文本身的权利归出版方所有：
- 附录 A 实例及其两种解释：`spec/` 的判定样例、`packages/scheduling/derived/appendix/`；
- Table 6/7/8 的数值：`packages/scheduling/derived/paper_tables/tables_6_7_8.json`；
- Fig.8 条块坐标（由像素分割得到，附误差界）：`packages/scheduling/derived/fig8/fig8_bars.json`。

需要读取论文原文的工具，通过环境变量 `LAB_PAPER_PDF` 指向你本地的副本。

## 许可证
本项目的代码与文档以 [MIT 许可证](LICENSE) 发布。它**不覆盖**：
- 论文本身及其衍生数据的权利（见上一节）；
- `deps/sapper` 子模块：以其自身的 MIT 许可证为准；
- 运行时从 npm 安装的 pi coding agent：MIT，以其自身许可证为准。
