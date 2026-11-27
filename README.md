# sapper-lab

面向**算法研发**的多 agent harness，基于 [sapper](https://github.com/N1nEmAn/sapper-v2) 的编排思想。
核心增量是**自建裁判链**：问题包（规则、实例、独立校验器、参考值）→ Runner（封存 manifest，在外部计量预算）→ 裁判判定 → 审计签署的比较。
第一个样例问题：Ding et al. 2024，生物制造中的三重约束流水车间调度（FSP-BPM&LB&T）。

## 从全新克隆跑起来
前提：macOS 或 Linux，**Python ≥ 3.10**（CI 用 3.12），**Docker 正在运行**（沙箱、M0 验收的 C3/C4/C6 需要）。

```sh
git clone <repo> sapper-lab && cd sapper-lab
git submodule update --init deps/sapper          # sapper 证据图（M0 的 C7 用到）
python3.12 -m venv .venv                         # bin/lab 默认使用 .venv/bin/python；也可以用 PY=/path/to/python 指定
.venv/bin/python -m pip install -r requirements.txt
bin/lab doctor                                   # 逐项检查 Python、依赖包、子模块、Docker；全部为 true 才往下走
bin/lab m0 accept                                # M0 的 7 条完成条件（DESIGN-v1.0 §10），约 30 秒，必须 7/7 PASS
PY=.venv/bin/python ci/check.sh                  # 完整 CI（含上一条），约 3 分钟
```
`bin/lab --help` 列出全部命令。`bin/lab m0 accept --no-docker` 只用于没有 Docker 的机器上做局部检查：它会跳过 C3/C4 的 Docker 部分和 C6，**结果永远是不通过**。

## MVP：一条命令跑通一次研究
先完成上一节的安装，并确认 Docker 正在运行。席位容器需要一份 Linux 版的依赖包，只需准备一次：

```sh
uv pip install --target ~/.sapper-lab/linux-deps --python-platform aarch64-unknown-linux-gnu \
  --python-version 3.12 --only-binary :all: jsonschema==4.26.0 psutil==7.2.2   # x86_64 主机把平台换成 x86_64-unknown-linux-gnu
bin/lab mvp run --fake                       # 脚本化席位，约 1 分钟；进 CI
bin/lab mvp run --real                       # DeepSeek 席位，经网关计量，卡预算 20 万 token（需 ~/.sapper-lab/secrets/deepseek.key）
```

一次研究按顺序做完下面这些（`docs/design/MVP.md`）：
1. **预登记**研究文件（主张、比较对象、判定规则），只公布 holdout 种子的承诺值；
2. **席位开发**：席位在 dev 实例上修改 BGA 代码，用 `dev.run` 试跑，然后冻结；
3. **验收**：验收卡接受冻结的交付；
4. **派生 holdout**：经批准后派生 9 个 holdout 实例，席位全程看不到；
5. **配对评测**：候选与原版 BGA 用相同的入口、参数和预算，在 Docker 中按"实例 × 种子"配对运行 27 对，由裁判签名判分；
6. **判定**：按预登记的规则得出结论，正、负结果都发布；
7. **公开与复核**：公开种子，任何人都可以离线复核。

每次研究的全部数据放在 `~/.sapper-lab/mvp/<study>/`（0700，不进 git），报告在其中的 `report/report.md`。中途被打断，用同一个 `--study <id>` 重跑即可从断点继续，不会重新抽样，也不会重复判分。复核公开结果：

```sh
bin/lab mvp verify --release <公开的 release 文件> --preregistration <报告中的 holdout 预登记摘要>
```

## 当前状态
- **M0（本地微型闭环）：已完成并签字**，见 `docs/M0-SIGNOFF.md`（agy 签整体，Codex 签沙箱部分与裁判服务）。`bin/lab m0 accept` 7/7，已纳入 CI。
- **M1**：计划见 `docs/design/PLAN-M1.md`。除复现趋势（M1-11，判定进行中）、rules@4 提案和 host_restricted 席位外均已完成。
- **MVP-0.1（标签 `mvp-0.1`）**：`bin/lab mvp run` 跑通预登记 → 席位改代码 → holdout 配对评测 → 公开复核的完整闭环，见上一节。默认席位是开源 pi coding agent 驱动 DeepSeek（`--harness pi`，D-016）。第一个干净的真实结论是 mvp-real-5：`supported`，27 对中 20 胜 7 负，p ≈ 0.0064。全部 5 次真实研究见 `docs/reports/MVP-real-5.md`。
- 所有决定及其依据：`docs/design/decisions.md`。

## 目录
| 路径 | 内容 |
|---|---|
| `spec/` | **冻结基线** v3.1.1（规范、schema、参考判定器、判定样例、协议向量、签字清单 `FREEZE.sha256`） |
| `lab/` | 生产组件：`ledger`（账本）、`sandbox`（Docker 沙箱）、`runner`（Runner 与本地 / Docker 后端）、`referee`（裁判服务）、`notes`（sapper 投影）、`dataset`（数据集校验）、`cli`（`bin/lab`）、`m0`（M0 验收） |
| `packages/scheduling/` | 问题包：数据集发布（tiny-v1、tiny-v1.1）、参考值、下界、生成器（`generator/`） |
| `solvers/bga/` | BGA 求解器（论文忠实版解码器为默认，D-003） |
| `conformance/` | 独立实现与对拍：一致性探针、枚举器、CP-SAT、各轮独立复审的对抗测试、Claude 的验收探针 |
| `runners/colab/` | Colab 开发后端（可选） |
| `experiments/` | 小批试运行（例如 `m0-pilot/`） |
| `docs/` | 设计（`design/`）、讨论与复审记录（`discussion/`）、工作包报告（`reports/`）、任务派发（`tasks/`） |
| `deps/sapper` | sapper 子模块（固定提交，不推送本地补丁） |

## 与 sapper 的关系
不在 sapper 源码上二开。sapper 以**子模块**形式固定版本接入：M0 只用它的证据图（Store），由 `lab/notes` 把裁判回执幂等地投影进去（只放身份与摘要，D-002）。M2 起再接 peers 和指挥官条令。sapper 自身的 3 个已知缺陷作为独立补丁，留在 sapper 的克隆里，不推送。详见 `docs/design/DESIGN-v1.0.md` §9。

## 关于论文
仓库不包含论文 PDF 和页面截图（出版方声明保留包括 AI 训练在内的全部权利）。请自行获取：Ding X. et al., *Modeling and scheduling a triply-constrained flow shop in biomanufacturing systems*, Journal of Manufacturing Systems 76 (2024) 333–350, doi:10.1016/j.jmsy.2024.08.007。需要读论文的工具（例如 Fig.8 检查器）通过环境变量 `LAB_PAPER_PDF` 指向你本地的副本。
