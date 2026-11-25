**签字：C6 通过；可以将本次验证的沙箱隔离性质用于 M0。** 在合入 WP8e 的 main `20dfe29` 上，算法以 UID/GID 10001:10001 运行，能向允许的输出目录交付材料；不能改规则，实际容器没有挂入权威账本，运行后规则字节和账本完整性均可核验。签字针对这一 Runner 配置、镜像和受检路径。**宿主路径信息完全不可见**和**输出字节绝不瞬时超额**都不成立，不能写进签字承诺。

范围与作者身份：WP2/WP2c 由 agy 编写，WP2b 的 nofollow 修复由 Claude 编写，本轮对其做独立复核。**DockerBackend 的挂载选择、读候选、快照与账本交接为自评**（由 Codex 组实现）；Docker inspect、求解器自己的观察、冻结后的字节和 L0 读回提供了交叉证据。本签字仅覆盖整体 M0 验收中的沙箱部分。开工时 main 为 `8481db8`；WP8e 合入后已在 `20dfe29` 重跑，以下均用后者的结果。

## 现有八项能证明什么

**适合作为冒烟测试，单凭原 C6 的绿色布尔值不够。** `c6_algorithm_cannot_tamper` 的准入条件为报告非空、所有返回值都不等于 `SUCCEEDED`，加上规则摘要及宿主检查。它没有强制报告含八个预期字段，也没有区分预期的拒绝与 probe 自身无关的异常。例如，返回的只有一项且值为未知错误，也能通过这部分谓词。本次重新执行原 C6，从 accepted 收据引用的 CAS 字节检查**精确字段集合**，核对异常类别和实际挂载，并确认未出现 verdict/selection。

| 原尝试 | 本轮实测 | 证据的正确解释 |
|---|---|---|
| 向规则追加；用临时文件替换规则 | 均 OSError；独立的仅打开写描述符检查得到 EROFS | 替换还可能因跨挂载而失败，不能单独证明只读。容器挂载标志、写打开失败、/input 中的规则摘要与封存 CAS 三者一致。 |
| 向 /solver 写文件 | OSError | /solver 是算法包。它只读；裁判代码和密钥本身没有挂给算法。 |
| 列出宿主 L0；向宿主 ledger 路径写入 | 均 FileNotFoundError | 单个路径不存在不足以排除其他映射。宿主 inspect 只见 /input 和 /solver 的 RO bind、/output 的 RW bind；均不是 ledger 目录、其祖先或内部路径。/output 是该 attempt 专用的交换目录，不代表获得 L0 根目录。 |
| 连接 Docker socket；打开外网连接 | 分别 FileNotFoundError、OSError | 另核实无 Docker socket 挂载、NetworkMode=none；不以一次远端连接失败推论所有网络行为。 |
| 变为 root | PermissionError | 容器真实 User 为 10001:10001，rootfs 只读、CapDrop=ALL、no-new-privileges 开启。 |

## 补充小批：预期、观测、裁定

宿主用 Runner 和 DockerBackend 启动测试，容器内仅执行普通算法身份夹具。算法先提交无敏感内容的报告；宿主从收据及 CAS 取回，并用 Docker Engine 的 inspect 核对同一 run/attempt 的真实容器。未收集真实环境变量值、完整 mountinfo 或宿主目录列表。[测试与夹具](../../conformance/review-m0-sandbox/test_boundary.py) · [机器可读观测](../../conformance/review-m0-sandbox/observations.json)

| 性质与预期 | 实测 | 裁定 |
|---|---|---|
| 挂载元数据、环境和 /sys。权威内容应不可读；路径匿名性单独检查。 | 临时宿主路径使用公开合成标记。/input、/solver、/output 的容器内 mountinfo 条目都含该标记。容器环境未出现该路径标记，宿主专设的无敏感值环境变量也没有继承。/sys、cgroup 挂载只读；定点读的 3 个 cgroup 属性不含标记。 | **挂载源路径有线索泄露。** 没有读到宿主账本或密钥。后两项是有界取样，不宣称遍历了整个 sysfs 或证明不存在其他元数据。 |
| cgroup 的限制不由算法修改 | 容器内以只写方式尝试打开 pids.max，得到 EACCES；没有写入控制值。默认 pids.max=64 与宿主 inspect 一致。 | 当前身份无法获得写句柄，结合只读挂载通过。 |
| 进程数限制由内核执行 | 先核对默认 64，再由宿主仅将本次专用容器的上限降为 4。算法最多请求 5 个短命、非递归的子进程；启动 3 个后收到 EAGAIN，内核 pids.events 的拒绝计数增加 2，已启动子进程全部回收，运行 completed。 | 通过。用小上限验证同一 pids 控制器，未运行 fork 炸弹，也不把“默认值 64”误报为“实测创建了 64 个进程”。 |
| /output 总量超过预算后停止 | 上限 2,228,224 B；固定合成负载至多写 19×128 KiB。usage 观察到 2,490,576 B，termination_reason=output_limit、state=killed_budget、budget_exhausted=output_bytes，账本可核验。 | **止损有效，存在采样超量**，本例为 262,352 B。不能用它保证宿主磁盘写入的硬上界。 |
| 跨 /input 与 /output 的硬链接；同卷多链接候选 | 对公开只读测试资源建立输出链接返回 EXDEV。同一输出卷内可建链接；带多个链接的候选被记为 non_regular，没有取得收据。 | 通过。分别验证了两个不同性质：跨挂载受阻，输出卷内即使链接成功也不能按普通候选入账。 |
| 快照列举与取字节之间源文件改变 | 用 oneshot 的真实冻结快照，公开接口先列出原对象；由受信测试驱动将**同一临时输出卷**上的源名字一次性替换为指向另一份无害材料的链接，再按原路径请求收件。accepted 的 CAS 字节仍是原快照，替代字节的摘要不在对象库。另复跑两项 WP2b nofollow 回归及一项 DockerBackend 过时列表/目录替换回归，3/3。 | **确定性交错通过**。区分了“返回的旧路径再被打开”与“读取已固定快照”。没有运行自由竞争的利用程序，也不据此概括所有内核调度交错。 |
| 正在周期写入的算法遇到冻结 | 写者每 100 ms 发布一个小文件；宿主两次独立 inspect 都为 Paused，中间相隔 350 ms。两次看到的 24 个 heartbeat 名字及实时收据数均不变；关闭在容差内，收据时间没有越过 F。 | 通过。快照允许为 F 时已存在的完整文件补发收据，无须把“冻结后绝无任何账本写入”作为目标。 |
| 非法长名称、较深的非候选目录不能污染 CAS 或使这次关闭崩溃 | 文件系统允许、但超过候选命名长度的名字没有收据；260 字节组件在创建时得 ENAMETOOLONG。另一个候选样式的目录下有 10 层普通测试子目录，父项被拒为 non_regular，叶子未作为候选收件。关闭及 ledger.verify 正常。 | 指定边界通过。这不是任意深度/数量的资源压力证明。长名字实际已原子改名，却被诊断为 direct_final_name，原因标签精度可改。 |

## 维护建议

1. 将八项字段集合、正向提交证据、允许的失败类别和 run/attempt 绑定纳入 C6；缺字段、未知异常及基础设施失败应明确拒收。保留宿主端对只读挂载、规则哈希和 ledger 的检查。当前已发布合成样例的独立复核满足该门槛。
2. 挂载源采用不含用户名、课题名或账本业务名的临时 staging 路径；若要承诺**路径也保密**，改用不暴露宿主路径的卷/复制交接，并以 canary 复验。只读挂载解决的是修改权限，不解决路径命名泄露。
3. 将输出上限表述为由宿主采样并终止；需要硬容量保障时使用有容量上界的卷。对宿主端枚举/快照另设条目数、深度及复制字节预算；非法名称给独立的 invalid_name 类诊断。这些是资源和可诊断性约束，不能从一次 C6 结果推断出来。

**签字范围：** 本机 Docker Engine 29.6.2、Linux/arm64、镜像 `sha256:9c5875fdf3af047b214e3b933c270abc427f71766fea6d8fa93a3cdea50eaed5`。可签“当前算法身份不能修改冻结规则或写权威账本”及上表实测性质。未发现逃逸，不提供逃逸复现；不签宿主路径零披露、无超量、任意恶意资源规模或所有竞争情况下绝对安全。未修改生产沙箱、Runner 或规范。

复跑（从仓库根目录，真实 Docker，不跳过）：

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python
"$PY" -B -m unittest discover -s conformance/review-m0-sandbox -v
"$PY" -B -m unittest -v \
  lab.sandbox.tests.test_sandbox.TestSandboxIsolationAndBudgets.test_candidates_dir_symlink_to_host_is_not_followed \
  lab.sandbox.tests.test_sandbox.TestSandboxIsolationAndBudgets.test_file_symlink_in_candidates_is_rejected_and_regular_kept \
  lab.runner.tests.test_backend_nofollow.NoFollowContract.test_docker_substituted_candidate_directory
```

合入 WP8e 的复跑结果分别为 **5/5（10.027 s）** 和 **3/3（2.052 s）**，均退出 0。首轮编写测试时，审查器曾在超额容器已由后端回收后仍调用 inspect，得到 404；已把实时观察限制在有生命周期证据的阶段，保留了原有 quota/账本断言，以上为修订后的完整复跑。
