# sapper-lab

面向**算法研发**的多 agent harness，基于 [sapper](https://github.com/N1nEmAn/sapper-v2) 的编排思想。
核心增量是**自建裁判链**：问题包（规则、实例、独立校验器、参考值）→ Runner（封存 manifest，在外部计量预算）→ 裁判判定 → 审计签署的比较。
第一个样例问题：Ding et al. 2024，生物制造中的三重约束流水车间调度（FSP-BPM&LB&T）。

## 当前状态
- **M0 互操作基线已冻结**：`spec/` 下的 schema v3.1.1，由 Codex 在 R10 独立复验后签字（见 `spec/SIGNOFF.md`）。
- 接下来按 `docs/design/PLAN-parallel.md` 分批实现 M0：账本、沙箱、Runner、裁判服务、端到端验收。

## 目录
| 路径 | 内容 |
|---|---|
| `spec/` | **冻结基线**：规范 `d2v3-schema.md`、可执行产物 `schema-v3/`（10 份 schema、参考判定器、33 个判定样例、14 个协议向量、完整链路、46 项反例）、签字清单 `FREEZE.sha256` |
| `docs/design/` | 设计文档 `DESIGN-v1.0.md`、并行开发计划 `PLAN-parallel.md`、数据集提案；历史版本在 `history/` |
| `docs/discussion/` | Claude / Codex / agy 的全部讨论轮次（R1–R10），以及 Codex 的独立探针和证据（`codex-scratch/`） |
| `docs/render/` | 附录 A 交互式甘特图 |
| `ci/check.sh` | 校验冻结清单 → 重建并运行全部规范套件 → 确认重建结果与基线逐字节一致 |
| `deps/sapper.lock.json` | sapper 的锁定版本（尚未接入，引入方式待定） |

## 校验
需要一个装有 `jsonschema` 的 Python：
```sh
PY=/path/to/python ci/check.sh
```

## 与 sapper 的关系
不在 sapper 源码上二开。sapper 作为外部组件，**M0、M1 不依赖它**；M2 起通过薄适配层接入它的证据图（Store）、peers 和指挥官条令。sapper 自身的 3 个已知缺陷，作为独立补丁提交给 sapper。详见 `docs/design/DESIGN-v1.0.md` §9。

## 关于论文
仓库不包含论文 PDF 和页面截图（出版方声明保留包括 AI 训练在内的全部权利）。请自行获取：Ding X. et al., *Modeling and scheduling a triply-constrained flow shop in biomanufacturing systems*, Journal of Manufacturing Systems 76 (2024) 333–350, doi:10.1016/j.jmsy.2024.08.007。
