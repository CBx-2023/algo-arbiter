# R9 · v3.1 M0 互操作冻结复验

**调度判定可冻结：33/33 精确匹配。整包暂缓冻结。** 发布包中的协议向量全部通过，但实际是 **9/9**，并没有第十个。完整链路的 **5 张收据、1 条关闭记录、1 条选取记录全部逐字段相等**。R8 的批机语义分歧已经消除。

暂缓整包有两条实质理由，都有选分后果：参考收件器允许关闭记录覆盖预登记容差；参考选取校验没有核对索引下的签名判定究竟属于哪张收据。前者把应剔除的 attempt 留在评分中，后者把同一组实验的赢家从 seq 3 变成 seq 5。冻结范围可以先划到调度 schema、33 例和已达成一致的正常链路，不必重新设计调度器。

## 独立复验读数

[判定探针](codex-scratch/r9/probe.py) 按 v3.1 §2.9 将“本次批成员的离场”与“整个连续访问的离场”分开处理，同批同作业的后一道工序按实例路线判定，与批成员数组顺序无关。先落盘全部实际结果，再读 33 份 expect。精确比对 status、objective、objective_matches_claim、违反项多重集合（保留每条内部 refs 顺序、resource、window、缺字段与 null 的差异），注册失败则比较错误列表。**没有一例需要用 expect 反调探针。** [33 例逐项比对](codex-scratch/r9/comparison.json)

- `r8-unblock-between-batches` 为 **valid/23**。真实件在非末道 unblock 完成时已离开批机，之后从缓冲区去别处的 route 不延长占用。
- `r8-batch-no-inbound` 为 **infeasible**，唯一诊断 C5.batch_release，refs=[B1,B2]，resource=M2，window=[3,null)。不再要求引用不存在的搬入。
- 原 25 例保持一致。反序三重占用、错摘要早停及新增“同一作业两道 op 入同一批”等也精确通过。

[协议探针](codex-scratch/r9/protocol.py) 在盲验阶段不调用参考收件器或选取器。从 §9 实现实时/快照排序、按已接受内容去重、计数/字节额度、拒收计数、确认冻结容差、best/last 和关闭后选取。先保存所有实际收据与关闭输出，再读取向量中的 expect。[协议逐例结果](codex-scratch/r9/protocol-comparison.json)

| 发布文件中的向量组 | 数目 | 结果 |
|---|---:|---|
| D−2 完成、D+4 完成、冻结确认超容差 | 3 | 收据序列、within_tolerance、problems 均匹配。前两者同判，后一例整次不计分。 |
| 已满额度遇重复（含重放）、限频后重新提交 | 2 | 均匹配。重复指向原接受 seq；仅被限频的内容以后仍能被接受。 |
| 快照最后一个名额，正序和逆序 | 2 | 都按文件名字节序得出相同结果。 |
| 关闭时刻的实时捕获、拒收记录封顶 | 2 | 前者报 R.capture_after_close 且不签收据；后者按上限记录。 |
| **合计** | **9** | **9/9，不能报告 10/10。** 仅复制 schema-v3 到空临时目录运行三个发布脚本后，仍只产生这 9 个，且所有 schemas/examples JSON 与原件逐字节相同。 |

**完整链路。** 六个事件（含 c1 的原样重放）导出五张收据：1 accepted，2 duplicate→1，3 accepted，4 rate_limited，5 snapshot accepted。重建的关闭记录包括拒收总数 2、已记拒收 2、容差通过；选取 seq **3**。每个对象都与发布文件逐字段相等，problems 为空。重建时只从关闭信封读取 events.json 本身无法提供的外部输入（run、attempt、请求/确认时钟、snapshot 身份等），按预登记协议计算派生字段。三份 verdict 作为上游签发输入，逐份验证演示 HMAC 及其与收据的身份、序号、raw 摘要。额外按 raw 摘要在 33 例中找到了 seq3 和 seq5 的原始解并重算；seq1 的对应字节未在这 33 份 schedule 中找到，未宣称其原始解由本次重放重造。[链路实际输出](codex-scratch/r9/chain-computed.json) · [逐字段比较](codex-scratch/r9/chain-comparison.json)

**冻结条件 3 通过。** 60、600 CPU 秒分别得到 `r-4326fd150f782be0edbcdfcf4eebca0a`、`r-51152b166e910e4d12effdd9c444febe`；只换幂等键仍得到前者。三子运行全部复用，同键异规格报 P.idempotency_conflict；人为在最后一个种子的短 ID 位置放入不同完整摘要，参考准入报 P.run_id_collision，前两个子运行没有被部分创建，账本前后相同。1 KiB 的不相容协议在父作业展开时被拒，未知实例也在展开前被独立探针拒绝。valid 缺 seq/raw/canonical 的对象不能通过 verdict schema；缺失接受收据或有效判定时，受信签发过程必须拒绝，不能把“有一串摘要”当收据存在性证明。修改正常选取为 selected_seq=999，参考校验报 S.selection_mismatch。[准入原子性记录](codex-scratch/r9/reference-admission.json) · [其余实测](codex-scratch/r9/audit-results.json)

## 必须改

**1. 容差只能来自冻结的 RunSpec，关闭事件不能放宽它。** [反例输入](codex-scratch/r9/attacks/close-tolerance-conflict.json) 使用正式向量中的 F=D+80 ms，预登记 tolerance=50 ms，只把关闭输入中的同名字段改为 1000 ms。独立实现标记配置冲突，within_tolerance=false；盲验后黑盒调用参考 intake 却得到 **within_tolerance=true、无问题**。应从运行所绑定的协议派生输出 tolerance，若触发记录也带了副本则必须一致，不一致时拒签或记基础设施失败。还应验证时钟因果顺序：[反例](codex-scratch/r9/attacks/inverted-close.json) 中确认早于请求，参考仍给 true。对于 deadline，至少保证 requested≤confirmed、截止关闭不以未到 D 的状态冒充到期快照，再比较预登记容差；exit 用其单独的“截止前观察退出”条件。

**我接受 §9.1 的公平口径。** 同一确认边界前的完整文件统一处理，超容差整次作废，消除了 R8 中两段不可区分历史要给不同评分的问题。它衡量的是“同一预登记容差下的冻结边界”，不是精确到 D 的同等墙钟。正式比较应保存每次实际 F−D 和 infra_failure；本轮只验证离线事件合同，未实测 freezer 的时延分布。问题是上述跨记录约束的实现，并非公平口径本身。

**2. 先验证 receipt ↔ verdict 的绑定，再选胜。** [最小反例](codex-scratch/r9/attacks/misindexed-signed-verdict.json) 完全复用链中已有、签名有效的文件，无需改判定或签名。把映射中 seq 3 错接为 verdict-1，seq 5 仍接 verdict-5。独立选取拒绝输入；参考 select 选了 **5**，再把这个结果交给参考 check_selection 返回 **空问题列表**。正确接线时两边均选 **3**。重新执行同一个选取算法能检出“把 selected_seq 手改为 999”，却不能检出传给它的索引本身错接。

最小修复：对每个被接受的 receipt，必须恰有一份来自指定 manifest/checker 的有效判定；逐条核对 run_id、attempt、候选序号、schedule_raw 与 receipt.raw_sha256。拒绝多余、缺失、错索引和重复判定。如果签名已在受信入口校验，可以复用该结果，但索引键仍必须与对象内签名字段一致。将本例加入跨记录负测，要求选取器返回明确的输入绑定错误，不能产出新的有效赢家。

**3. 使协议向量的冻结条件与发布物一致。** 规范和任务明确要求十条，发布物实际九条。已备好一条带人工预期的[候选第十条](codex-scratch/r9/attacks/proposed-10-equal-time.json)：同一 captured_at 的三个实时事件逆序输入，按 capture_id 先接受 a，再把 b 记 duplicate→1，c 因限频被拒；随后快照重现已接受内容，超过拒收记录数，仅累计，原 capture_id 的重放不增加计数。独立与黑盒的收据、关闭记录及问题列表相同，总拒收 3，记录 2。可采用此例或同等区分力的第十条，按正式向量格式发布并独立跑到 **10/10**。本地额外案例不冒充已发布案例。

## 建议改

- **区分原样重放与捕获 ID 数据冲突。** 同一 capture_id、同一事件只处理一次，现有链路已验证。[同 ID 不同摘要](codex-scratch/r9/attacks/same-capture-id-different-content.json) 违反“每个事件唯一”的受信生产者前提；参考静默当重放，独立侧发完整性信号。建议持久化事件指纹，同键异内容进入恢复错误，不把它当 solver 的新候选，也不要分配新 seq。此项属于异常生产者处理，不推翻正常重放协议。
- **不要把准入预算写成语义证明。** P.protocol_bytes 已解决 R8 的“父作业上限低于实例预算”问题。§11 的 512 B/记录仍是工程预算，额外空白等表示开销可能让语义合法的 JSON 超出 raw 上限；运行时报告 R.bytes 即可，不能据此断言时间表不合法。
- **补强链路的自包含重放。** 现有链路在“已签判定 → 选取”层面可重建；若也要声称“原始解 → 全部判定”能独立重放，可把三个已接受候选的确切字节、冻结 manifest、协议及关闭触发输入放在 chain/ 里，以摘要引用，避免依赖演示占位 manifest 或借用别的 case。该工作与包的脚本能否独立重建是两件事。

## 可以保留

| R8 项 | v3.1 裁定 | 新证据 |
|---|---|---|
| 批机中途卸载、无搬入交接 | **已解决** | 原两处分歧已达精确一致。[提前卸载](codex-scratch/r9/attacks/early-unload/schedule.json) 仍报 C2.unblock；[跨三批](codex-scratch/r9/attacks/three-batch-holder/schedule.json) 中 B1 已释放，但 B2 的终点成员仍占位，下一批只与 B2 冲突，refs=[B2,B3,TNew]、窗口 [23,null)。均与黑盒一致。 |
| 批成员路线关联及 holder | **已解决** | [同作业双工序反序](codex-scratch/r9/attacks/membership-order-reversed/schedule.json) 仍精确指向路线靠后的 J1.2 和 B1。[离散机提前离场且有重叠](codex-scratch/r9/attacks/discrete-early-release-overlap/schedule.json) 同阶段同时报 C2/C3/C4、两侧一致，没有因一项错误而释放资源或漏掉冲突。 |
| 关闭、去重、额度、平局与选胜 | **正常事件顺序已解决；跨记录完整性部分解决** | 九个发布向量均过，新等时/额度组合两侧也相同。两个 24 的平局，best 取 seq3、last 取 seq5。F 为资格边界可以保留；容差来源和判定错接两例必须修。 |
| 实例 × 协议兼容、短 ID 和幂等准入 | **已解决** | P.protocol_bytes 前置、完整摘要检测短 ID 冲突、父作业全拒不部分写入均已验证；这里注入的是账本冲突，不是声称找到了 SHA-256 碰撞。 |
| 运行样本与重建 | **已解决原有重建依赖；样本数说明需改** | 完全独立的临时目录下三个随附脚本均退出 0，46 项随附反例执行通过，生成文件与发布文件无字节差异。vendor 生效；生成器同样仅产生九个协议向量。[重建日志](codex-scratch/r9/upstream-checks.txt) |

**下一次冻结签字只需复验这三处：** 33/33 保持；把正式协议向量补到 10/10，容差冲突与倒置时钟不能得到有效评分；把已有签名判定放错序号必须在选胜前被拒。正常链路仍应选 3，last 仍选 5。不需要重开调度规则讨论，也不需要等生产 Runner 完成。[复跑说明](codex-scratch/r9/README.md)
