# 批 1 · agy 名下的工作包

先读 `docs/tasks/README.md`（共用规则）。你是这一组的 lead：WP2 建议你亲自做，其余可以派 subagent 并行。worktree 已由 Claude 建好。

| WP | worktree / 分支 | 目录所有权 |
|---|---|---|
| WP2 求解器沙箱 + 隔离验收 | `sapper-lab-wt/wp2-sandbox` / `wp2-sandbox` | `sandbox/`、`lab/sandbox/` |
| WP11 Ding 生成规格 v0 + 结构诊断 | `sapper-lab-wt/wp11-generator` / `wp11-generator` | `packages/scheduling/generator/` |
| WP12 BGA 求解器包 | `sapper-lab-wt/wp12-bga` / `wp12-bga` | `solvers/bga/` |
| WP14 Colab 开发后端（低优先级） | `sapper-lab-wt/wp14-colab` / `wp14-colab` | `runners/colab/` |

## WP2 · 求解器沙箱 + 隔离验收（关键路径，优先）
- **背景**：Docker 已经启动（linux/arm64，cgroup v2，18 核，虚拟机内存 8 GB）。
- **功能**：
  1. 求解器镜像：非 root 用户、只读根文件系统、**无网络**、`/input` 只读绑定且**只放当前这一个实例**、`/output` 和 `/work` 可写并限制大小、不挂载 Docker socket、宿主家目录和任何 L0 路径；
  2. 宿主侧 Python API（`lab/sandbox/`），供 Runner（WP8）调用：`launch(spec) -> handle`、`poll()`、`pause()`（cgroup freezer，即 `docker pause`）、`confirm_paused()`、`snapshot(dir)`、`kill()`、`usage()`（CPU 秒取自 cgroup v2 的 `cpu.stat`，外加内存峰值和墙钟）；
  3. 预算强制：超出 CPU 秒、墙钟或内存时由宿主侧终止，并记录原因。
- **隔离验收**（在容器内以求解器身份实测，必须全部失败）：写 `/input`、访问网络、读宿主路径或 L0、找到 Docker socket、提权。
- **小批实测**：
  1. 一个玩具求解器：按 anytime 协议，每秒向 `/output/candidates/` 原子写一个候选，内容取 `spec/schema-v3/examples/cases/g11-none/schedule.json`；宿主侧能实时看到文件，截止时 pause → 确认 → 快照；
  2. **冻结延迟分布**：pause 请求到确认之间的延迟，测 30 次，报告 P50 / P95 / 最大值。§9.1 的容差要据此预登记；
  3. CPU 计量：一个 busy-loop 跑 5 秒，计量误差要报告出来。
- **接口**：在 `docs/reports/WP2.md` 写清 API 和实测数字。

## WP11 · Ding 生成规格 v0 + 结构诊断
- **依据**：`spec/d2v3-schema.md` §6 的缺口表（G1–G12 和另外 4 项），以及你在 R4 的发现。
- **功能**：
  1. GeneratorSpec v0：把所有缺口参数化，并给出 `ding-replica` 的默认组合；
  2. 生成器输出 instance@3 格式的实例；种子分流，实例种子和算法种子分开；
  3. 结构诊断：载荷、跳过率、批位置、路线长度、矩阵性质（含三角不等式）；
  4. 能从论文 PDF（`/Users/hihi/Projects/Search/sapper-v2/2024_Ding et al_...pdf`，只读，**不要复制进仓库**）提取 Fig.8 的矢量坐标就提取，得不到就写明原因。
- **小批**：27 个配置 × 每个配置 2 个种子 = 54 个实例。只做结构诊断，**不拿 Table 6 / 8 的结果反推参数**。每个生成的实例都必须通过注册检查（`ding_m0_ref.register`，黑盒调用）。
- **交付**：生成器、诊断报告，以及 54 个实例的 catalog 草稿（不进 `spec/`）。

## WP12 · BGA 求解器包（算法实现：不得修改裁判、规范和数据集代码）
- **依据**：论文 §4（BGA），求解器 I/O 契约（`spec/d2v3-schema.md` §12）。
- **功能**：按 I/O 契约实现 BGA：从 `/input` 读实例、规则和参数，按 anytime 协议往 `/output/candidates/` 提交 schedule@3；解码器自己写，按 ding-m0 的规则（v3.1.1）构造合法的完整时间表。
- **小批**：附录 A（两种规则），spec 中作业数 ≤ 3 的 golden 实例，WP11 产出后再加 2–3 个小规模生成实例。种群 40、迭代 100（论文参数），每个实例只跑 3 个种子。
- **验收**：每个提交的候选都经参考判定器（黑盒，作为公开的开发评估器）判为 valid；附录 A 在 per_unit 规则下目标值应 ≤ 76.0（论文给出的轨迹就是一个可行解）；报告每个实例的目标值、耗时和评估次数。先在宿主上直接跑；WP2 完成后，再到沙箱里跑一次。

## WP14 · Colab 开发后端（低优先级，先做 WP2、WP11、WP12）
- 按 DESIGN-v1.0 §8.2 实现 ColabDevRunner 的最小版本：固定 nbh 加四元组、WAL、对账回收、陌生 endpoint 不动。
- **小批**：只开一次最小 CPU 会话，跑一个 echo 级别的任务，验证回执丢失后的恢复路径；**CU 总花费上限 2 CU**，报告前后余额。
