# 批 10 · Codex：M1-5 独立 MIP 模型（M1 的第一项，不依赖 M0 签字）

依据：`docs/design/PLAN-M1.md` 的 M1-5。worktree / 分支：`sapper-lab-wt/m1-mip` / `m1-mip`（从 main 拉出）。目录所有权：`conformance/mip/`、`docs/reports/M1-5.md`。

1. 用 HiGHS（`highspy`）或 PuLP + HiGHS 建一个**独立的** MIP 模型，覆盖冻结的 ding-m0 语义：per_trip 与 per_unit_at_batch 两种计时，none 与 trip_to_supply 两种卸载规则。**不读、不导入** `ding_m0_ref.py` 和 `conformance/cpsat/`，只依据 `spec/d2v3-schema.md`。依赖写进 `conformance/mip/requirements.txt`，版本固定。
2. **小批对拍**：tiny-v1.1 的 6 例，加上 `sample_54` 中最小的 3 例。三方对拍：MIP 的最优值要等于 CP-SAT 和枚举器的结果（枚举器只覆盖 tiny）；MIP 的最优时间表要经冻结裁判判为 valid，且目标值一致；MIP 的下界不高于已知最优值。求不出最优的，如实标注 time_limit 和当时的界。
3. 报告与 WP13 CP-SAT 的建模差异，以及两者结果一致或不一致的地方；记录求解时间。
4. 在合入 main 后的目录上跑完整 CI，全绿再交付。新测试放在 `conformance/mip/`，并说明怎么加进 CI。
