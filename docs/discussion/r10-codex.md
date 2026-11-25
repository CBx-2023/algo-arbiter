签字：v3.1.1 冻结为 M0 互操作基线。

三项签字条件全部通过。冻结对象是本次核验的 `d2v3-schema.md` 与 `schema-v3/`：包括 ding-m0 实例、规则、调度判定和诊断，规范化与内容摘要，运行身份、收件、关闭、判定绑定、选取，以及配套 schema、参考附件和复验样例。生产裁判、Runner 的真实进程树冻结与资源计量、生产签名与密钥管理、持久账本及 M1 新规则仍按各自里程碑验收。此次签字未执行仓库迁移。

## 签字依据

| §16 条件 | 独立复验结果 |
|---|---|
| 1. 调度判定保持一致 | **33/33 精确匹配**。包括注册错误、status、重算 objective、自报值匹配标记，以及违反项的 code、有序 refs、resource、window。非末道 unblock 的案例仍为 valid/23；无入站交接的 C5 仍引用 [B1,B2]、M2、[3,null)。[逐例比对](codex-scratch/r10/comparison.json) |
| 2. 协议向量和无效关闭 | 发布文件有 **14 个不同名称的向量，14/14 精确匹配**。按序比较每张收据的 seq、文件名、状态和 duplicate_of_seq，并比较 within_tolerance 与问题列表。额外将三个异常关闭用于有可行候选的评分流程：容差冲突、时钟倒置、提前关闭分别报 R.close_tolerance_conflict、R.close_inverted、R.close_premature，全部得到 within_tolerance=false、outcome=infra_failure、selected_seq=null。[向量结果](codex-scratch/r10/protocol-comparison.json) |
| 3. 先绑定，再选胜 | 保留原始演示签名，把 seq 1 的判定也挂到 seq 3。独立选取器与发布附件均报 **S.binding，不产出选取结果**。正常关联下，两份可行解均为 24 tick，best 取 **seq 3**，last 取 **seq 5**。缺少判定、给未接受的 seq 添加判定、指定 manifest 或 checker 不符也均在选胜前被拒。[绑定与选取结果](codex-scratch/r10/signoff-results.json) |

我只按规范文字更新 R9 的独立探针，先写实际判定，再读预期；调度语义此次未变。独立比对完成后才调用发布附件的公开接口作黑盒对照。补充测试中，R9 探针最初仍在 infra_failure 的选取记录中列出已有候选，虽未产生赢家，但该对象不符合 selection@2 对空候选列表的要求。已按 §9.4 修正独立探针，重新逐字段比较三种无效关闭的选取对象，均一致；这是测试侧修正，发布物未改动。

## R9 六项复核

| R9 项 | 状态 | 本轮证据 |
|---|---|---|
| 必须改：容差来源与关闭时钟 | 已解决 | 预登记 50 ms、关闭输入写 1000 ms 时，签出的关闭记录仍取 **50 ms** 并禁止计分；确认早于请求、deadline 模式在 D 前发起关闭也禁止计分。以确认冻结为资格边界、延迟超过预登记容差则整次不计分，这一公平口径可冻结。 |
| 必须改：收据与判定错接 | 已解决 | 错接的判定本身签名有效，仍因 candidate_seq、schedule_raw 不符及重复挂接被拒；S.binding 返回时没有赢家。此项覆盖了 R9 实际将赢家从 3 改成 5 的反例。 |
| 必须改：向量数与发布物一致 | 已解决 | 原有九条、新增的等时/拒收上限/重放向量，以及四个冲突或时钟异常向量均已正式发布，合计 14 条。 |
| 建议：区分 capture_id 重放与冲突 | 已解决 | 原事件重放不新增收据；同 ID 异内容报 R.capture_id_conflict，保留第一次事件、不分配第二个 seq。 |
| 建议：字节预算措辞 | 已解决 | §11 明确 512 B/记录是工程准入预算，超限报 R.bytes；即使 JSON 语义合法，表示开销也可能使它超限。前段仍有“真正失控的输出”这一概括，冻结时按后面 v3.1.1 的明确条款解释。 |
| 建议：链路自包含 | 已解决 | 仅用 chain/ 内的候选字节、实例、规则、协议、关闭输入和 demo manifest 即可重放，不再从其他 golden 借原始解或从预期关闭记录借时钟。seq 1 重算 infeasible，seq 3、5 各为 valid/24。三份候选的原始与规范摘要、判定违反项、manifest/checker 绑定及演示 HMAC 全部通过。 |

正常链路的 **5 张收据、1 条关闭记录、1 条选取记录**与发布样本逐字段相同。在空临时目录复制整个发布包后，生成 schema、重建样例及负测三个脚本均退出 0；重建的 **166 份 schema/样例 JSON** 与源包逐字节一致。[正常链路对照](codex-scratch/r10/chain-comparison.json) · [重建日志](codex-scratch/r10/rebuild.log)

## 迁移核对

为防止迁移时拿错同名文件，已为本次签字的规范和发布目录生成[逐文件 SHA-256 清单](codex-scratch/r10/freeze-files.sha256)。清单共 **251** 项，清单本身的 SHA-256 为 `008fabcdd91f46f193ffb0b20fe9909161633060782e3479dbdccdb688d212b0`。这是工程验收的内容指纹；链路中的 HMAC 使用公开演示密钥。迁移后可先核对清单，再运行[独立复验步骤](codex-scratch/r10/README.md)。

**本次签字范围内的未决项：无。**
