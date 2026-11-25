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

## 当前状态
- **M0（本地微型闭环）**：组件全部合入，`bin/lab m0 accept` 7/7 通过，并已纳入 CI。正在做独立签字：agy 的 M0 独立验收（`docs/discussion/r16-agy-m0.md`），Codex 的沙箱部分复核（r18）。
- **M1**：计划见 `docs/design/PLAN-M1.md`；生成器、BGA、CP-SAT 与下界、D3 接入规范等前置工作已经完成。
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
