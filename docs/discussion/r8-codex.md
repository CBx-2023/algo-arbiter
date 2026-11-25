# R8 · v3 互操作基线复验

**独立精确比对 25/25；公布的两项测试门槛均通过。建议冻结这 25 个 golden，暂缓冻结整份 v3。** 一个新时间表在独立探针中是 **valid，目标 23 tick**，参考判定器黑盒却报 **infeasible**。分歧发生在真实 lot 通过中途 unblock 离开批机之后。另一个新例暴露了没有入场搬运时 C5 诊断不唯一。第三个需要定稿的是截止快照的授权边界，它能决定一个更好的候选有没有资格入榜。这些都在当前 M0 范围内。

## 复验方法和通过的部分

我按 §2–3、§10–11 更新了自己的 [probe.py](codex-scratch/r8/probe.py)。未读 ding_m0_ref.py 或 build_examples.py 的实现。先计算全部实际结果并写入 [computed.json](codex-scratch/r8/computed.json)，再开 expect 做第二遍比对；不按样例名分支，不拿 expect 生成诊断。比较 stage、status、objective、objective_matches_claim、违反项数目及每项 code / 有序 refs / resource / window；只忽略规则允许忽略的诊断列表顺序和 message。注册失败单独比较错误列表。[25 例逐项结果](codex-scratch/r8/comparison.json)

| 检查 | 结果 |
|---|---|
| 25 个发布样例 | **25/25**。附录两规则分别为 732/760；G11 重绑同时报 V.unload_missing 和 C5，后者精确引用 B1/B2/T4、M2、[13,null)。两份错误自报仍 valid，重算 24、matches=false。注册溢出仅报 I.initial_buffer，未签候选判定。 |
| 运行规格与运行 ID | 同一输入、种子和算法，60 秒为 `r-dac92f1725203e653e6572ce5645bd3a`，600 秒为 `r-29257bb1f9abc789f5867b19f042097b`；只改幂等键仍是前者。独立推导和事后黑盒一致。 |
| valid 与候选绑定 | 去掉 seq、raw、canonical 的 valid 被官方 schema 拒绝；公开 valid 示例与 accepted 收据的 run、attempt、seq、raw 摘要一致，含签发身份的演示 HMAC 独立复算通过。**这验证了表示和样本关联，不证明生产签发器会查账。** 填有摘要但账本不存在接受收据的对象，单文档 schema 无法发现，签发服务必须拒绝。 |
| 解析、摘要、原负测 | 独立重放 **17/17** 个规范化向量，包括一对顺序不同但规范摘要相同的时间表。随后在临时副本执行 make_schemas、build_examples、negative_tests，均退出 0，随附 **33 项**通过。未写入 schema-v3。仅复制 v3 目录到空目录时构建脚本会找不到上轮攻击素材；补齐来源目录后通过。这是重建依赖，不影响对已发布 fixture 的 25/25。 |

**R7 的 18 个边界项已逐一对上。** 11 个调度项中，touching（9）、same-tick（7）、terminal-unblock（3）、wrong-claim（24，matches=false）有效；batch-too-early 报 C9，virtual-in-two-batches 报 S.virtual_membership，borrowed-route 有三条 S.owner，missing-route 报 S.route_missing，ambiguous-lot-id 报 S.dup_id，zero-self-route 同时报 S.self_transport 和 S.route_extra，initial-overflow 注册拒收。7 个运行/编码项中，valid-without-candidate、空 counted_phases、尾换行 ID、孤立代理项被拒；live_capture 恰等截止时不符合资格；budget60 与 budget600 得到不同 ID。前四项语义变更合理：原地加工无需伪造零长行程；允许末道卸走可让出设备而不加到本作业完工时刻；虚拟件被两个批表引用是静态关系错误；搬了别人的 op 是所有权错误，引用本身确实存在。

### R7 五项核账

| R7 冻结项 | 裁定 | 理由 |
|---|---|---|
| ① lot、访问与转移 | **部分解决** | 整件身份、所有权、同机 route、终点卸载已可互操作。§2.9 对“已实际通过非末道 unblock 离场”和“连续在同一批机加工”仍有两种释放时刻。 |
| ② 阶段、诊断与证据 | **部分解决** | 原 25 例完整一致；holder 三重冲突、错摘要早停也一致。无入站搬运的后批触发 C5 时，规范要求的第三个 ref 没有指代对象。 |
| ③ run_id 与预算 | **已解决（R7 两个可复现实例）** | 不同预算产生不同 ID，solve 是必计阶段，幂等键不影响身份。128 位缩写不是数学上无碰撞，账本仍应核对完整摘要。 |
| ④ 截止、重复与选取 | **部分解决** | 区分收件/判定，Runner 分配序号、保留原始字节、截止后可校验的方向成立。实际冻结滞后、同一次快照中多个候选并列、重复与额度同时命中时尚不能唯一选胜。 |
| ⑤ 严格解析、摘要与 I/O | **已解决（本次 M0 复验范围）** | 17 个向量一致、原 7 个运行/编码项对上；文档已列输入、工作区、输出、argv 与受限资源路径。生产中的挂载隔离与跨语言实现不在本轮验收。 |

## 必须改

**1. 批机释放应由“这次物理访问的实际离场 OT”决定。** [unblock-between-batches](codex-scratch/r8/attacks/unblock-between-batches/schedule.json) 使用两个偶数载荷，无虚拟件，也无资源争用：

| tick | 事件 |
|---|---|
| [1,11) | J1 在 M2 完成 B1，加工到 11。 |
| [11,12) | J1 通过合法的**非末道 unblock** 从 M2 运回 M0。M2 此后为空。 |
| [12,13) | J2 从 M0 运入 M2，B2 在 [13,23) 加工。 |
| [15,16) | J1 从 **M0 到 M1** 执行下一道 route，随后 [16,18) 加工。 |

按 §2.4 允许的中途转运和 §2.9“离开批机的那次搬运”，B1 在 12 释放，B2 合法；两件分别在 18、23 完成。参考器黑盒返回 **C5 [12,16)**，表现为将已不接触 M2 的下一道 route 算作 B1 清场。作为对照，将 [11,12) 改为同一物理移动的**末道 unblock**，[terminal-unblock-batch](codex-scratch/r8/attacks/terminal-unblock-batch/schedule.json) 在两个实现中都 valid/23。故此差异并非边界 tick、批容量或搬运耗时引起。**建议修改文字与参考输出：出站取结束该次物理占位的第一趟离机搬运，route 或 unblock 均可，不分末道与非末道。** 把这一对同时加入 golden。

**2. 定义相邻批次原地交接的含义及没有入站时的 C5 引用。** [batch-no-inbound](codex-scratch/r8/attacks/batch-no-inbound/schedule.json)：同一真实件两道工序均在 M2，B1=[1,3)、B2=[3,5)，没有第二次入场；末道后于 [5,6) 离场。两个实现都按现行“清空才释放”判 infeasible，也都实际输出两个 batch ref；但独立窗口是 **[3,6)**，黑盒是 **[3,null)**。§2.9 同时写了“离开批机的那次搬运”“下一道工序的 route；没有就是 +∞”，两个实现据此作了不同解释。§3.2 要求加“后到批次最早的入站 transport”，此处根本不存在。

最小修订有两个选择。若 M0 **不支持**成员跨批原地交接，就规定该批成员没有本批专属离场时取 +∞，C5 无入站时 refs 明确为 [holder_batch,current_batch]，需要换批时先合法卸载再进入；若支持原地交接，则另定义同一成员何时把占位交给下一批，可能使本例合法。倾向前者以保持现有“全体先离场”规则；中途已卸走的上一例仍应 valid。无需修改已通过的 25 个期望。

**3. 把“截止快照”和“重复/额度”的结论落成可重放的同一个收件状态机。** [延迟冻结双历史](codex-scratch/r8/attacks/delayed-freeze.json) 是协议反例，不是对真实 freezer 延迟的测量：名义截止 D、确认整树冻结 D+8 ms、L0 落盘 D+12 ms。文件可能在 D−2 或 D+4 完成。两条历史给出相同的最终快照及现有收据字段；按“名义截止前完整”只有前者合格。记录延迟有审计价值，却不能追认文件在 D 已存在。仅凭 basis=deadline_snapshot 和 received_at 无法区分两者。

- 明定采用哪条公平口径。可选“严格 D，只有 D 前已被受信方固定的字节计分”，或“以确认冻结为实际边界，预登记延迟容差、超差计 infra_failure”。后者不能同时宣称严格 D。保留单调时钟下的请求/冻结完成/退出证据和 snapshot_id；不可只保存 solver 文件时间。exit_snapshot 必须确认整个可写输出的进程树已停止写入。明确先关闭 live 收件、再把同一批快照候选摄入、最后关闭 attempt。
- [duplicate-at-quota](codex-scratch/r8/attacks/duplicate-at-quota.json) 中，seq1 已收 A，5 ms 后另名相同字节，又同时触发限频与已满额度。§9.2 可给出 duplicate、rate_limited 或 over_quota；三者的拒收计数与重复回执不同。若此前 A 是**被限频拒收**，稍后在合法时窗重新提交 A 应否入选，更会改变成绩。建议只对已接受内容做语义去重；把重启重放同一收件事件与用户再次提交相同内容分开。用捕获事件身份做重放键，内容摘要做接受去重键。冻结先后次序、各额度计“尝试”还是“接受”、超拒收阈值的留痕以及同刻多文件的稳定次序。尤其是最后一个名额和 last_valid，不能由目录遍历顺序决定。
- selection 应校验 selected_seq 确实存在于本 attempt 的 eligible、valid 集合，且按重算值/序号胜出。[unbound-selected-seq](codex-scratch/r8/attacks/unbound-selected-seq.json) 的 selected_seq=999，但是列表只有 1、2，实际仍通过 selection schema。跨记录条件可以交给受信选取器，不必硬塞进 JSON Schema；应配上可执行选取向量。这不是伪造签名实验。

## 建议改

- **更正 §11 最后一个推论。** 计数 T≤2L+2B、总数≤3L+4B 仍成立；512 B/条是准入预算。已注册不推出在任意 RunSpec 下必可提交。实测 [tiny-protocol-budget](codex-scratch/r8/attacks/tiny-protocol-budget.json)：附录 A 注册成功，1024 B 的 max_candidate_bytes 也符合 runspec schema，但有效的紧凑时间表进入阶段 0 就报 R.bytes。事实上仅 41 条必填 process 对象连键名与标点就超过 1 KiB。建议在父作业展开时检查实例与 protocol 的组合；至少不得将不相容的实验预算误报为算法无可行解。
- **run_id 碰撞与复用。** 32 个十六进制字符是 128 位；在均匀哈希假设下，十亿子运行的生日碰撞概率约 1.5×10⁻²¹。未构造哈希碰撞，也没必要找。建议短 ID 用于展示/定位，同短 ID 异完整派生摘要必须报冲突；同幂等键异父规格另作独立冲突处理。数组重排或把同一实例放入不同父批次，会派生不同 ID；这是当前“父规格决定身份”的结果，科学去重可另建子任务语义键。
- **单条 schema 合格与整段账本自洽分开测。** runtime 的 accepted 与 deadline_snapshot 示例如果作为一个运行一起读取，其 run/attempt 和原始摘要相同、序号 2/3 不同，两条均 accepted；按去重语义第二条应是 duplicate。若设计为相互独立的示例，给它们不同 run/attempt，另加一套收件→判定→选取通链 fixture。签名通过能确认签发者和字节，不能单独证明候选确在受信队列里。
- **区分独立安装验证和重建来源。** 已发布的 25 例及独立比对可以只用 v3；从零重建生成产物另依赖前轮素材。把重建前置材料及版本列在发布清单里，避免把找不到旧 fixture 当作 schema 编译失败。

## 可以保留

- holder 扫描线的并列规则经新例验证：[triple-holder](codex-scratch/r8/attacks/triple-holder/schedule.json) 三趟同 tick 到同一离散机，两个实现都只报告以 T1 为 holder 的两条 C3 和两条 C4；反转 transports 原序结果不变。终点不离场的 holder 引用最后一个 op，窗口 end 为 null，含义清楚。
- 同机连续工序、前步有 unblock 时重新入站的静态规则可以保留。[重排同机往返](codex-scratch/r8/attacks/same-machine-unblock-shuffled/schedule.json) 两边均为 valid/7，不依赖提交数组顺序。
- 早停规则可以保留。[摘要错误且存在重叠](codex-scratch/r8/attacks/wrong-digest-and-overlaps/schedule.json) 两边均只报阶段 4a 的 S.ref、refs=[]。后续物理错误不参与正式 verdict 是正确的；这是对错误题目的提交，不能把它的物理诊断作为可信成绩。若需调试，另开不签发的诊断模式。
- 在注册条件下，所有真实 lot 的总数≤缓冲容量，且只有单个真实 lot 占一个位，因而**任意路径合法的时间表**不可能单独违反 C0。这说明初始缓冲满载的对照有价值，但无需寻找一个所有前提都合法、唯独 C0 超容的见证。探针用该不变量处理缓冲；它不是生产流式解析器或真实预算监督者。

**复验条件：** 保留已有 25/25、17/17 和原负测；新增非末道卸载 + 原地连续批的 golden，要求两个实现对状态、目标、refs、window 完全一致；新增两条延迟冻结历史、重复/额度冲突和不存在的 selected_seq，要求相同受信事件输入唯一导出收据和选胜结果。修订的是当前合同中已实际出现的分歧，不需要等 M1，也不要求先实现生产 Runner。[复跑说明及全部工件](codex-scratch/r8/README.md)
