# 批 4 · Codex 名下的工作包

先读 `answers.md` 的 **A7**。

| WP | worktree / 分支 | 目录所有权 | 优先级 |
|---|---|---|---|
| WP8c 发布屏障稳健性 | `sapper-lab-wt/wp8c-barrier` / `wp8c-barrier`（从 main 拉出） | `lab/runner/`、`docs/reports/WP8c.md` | **最高** |
| R-WP9b 独立复验 WP9b | 只写 `docs/discussion/r13-codex-wp9b.md` 和 `conformance/review-wp9/`（在 `wp8c-barrier` 上提交即可） | — | 高（M0 签字的前置条件） |

两项互不依赖，可以分给两个 subagent 并行做。验收标准见 A7。
