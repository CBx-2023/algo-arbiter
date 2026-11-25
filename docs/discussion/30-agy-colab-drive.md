# Google Colab 与 Google Drive 通道勘察与实测报告

> 迁入 sapper-lab 时已脱敏：Google 账号、GCP 项目 ID、OAuth 客户端 ID 和云盘已有目录名已替换为占位符；原文只保留在本机 `sapper-v2/agents/harness-design/`。

> 执行者：Antigravity（Gemini 4 Neon，tmux 窗格 `%24`）  
> 任务 ID：`HD-1125-agy-colab`（第 1 步）  
> 实测时间：2026-11-25 14:55–15:16 CST  
> 合规声明：全程未删改/移动/重命名任何已有 Drive 文件，未修改本仓库源码，未向任何远端上传仓库代码或论文；仅在 `<colab-account>` 的 Drive 专用沙箱目录 `sapper-harness-sandbox/` 内写入一个 149 字节合成探针 JSON 用于读写验证（详见第 3.2 节）。

---

## 1. 可用通道盘点总览

| 通道 | 工具 / 路径 | 账号 / 项目 | 认证方式 | 当前状态 | 能否无人值守 |
|---|---|---|---|---|---|
| **Google Colab CLI（主力算力通道）** | `/Users/hihi/.local/bin/colab`（`google-colab-cli 0.8.0`，uv 工具安装） | `<colab-account>` | OAuth2（macOS Keychain `google-colab-cli/oauth_token`，自动刷新） | **已打通并实测通过**（余额 `2499.97` CU，已实测 T4 GPU + CPU + 文件收发 + SSH） | **是**（`new`/`run`/`exec`/`upload`/`download`/`ssh -- CMD`/`stop` 均无交互） |
| **Google Drive for Desktop（主账号挂载，与 Colab 同号）** | `/Users/hihi/Library/CloudStorage/GoogleDrive-<colab-account>/我的云端硬盘`（`DriveFS 134.0.1.0`，15:10 新登录挂载） | **`<colab-account>`**（与 Colab/`gcloud` **已统一同号**） | Google Drive 桌面客户端已登录 | **只读列举 + 沙箱读写均已验证通过**（根目录 4 项已有条目 + 新建 `sapper-harness-sandbox/probe-20261125.json` 读写校验通过）；POSIX `df -h` 不暴露云端配额 | **是**（本机 POSIX 读写自动同步云端） |
| **Google Drive for Desktop（另一挂载账号）** | `/Users/hihi/Library/CloudStorage/GoogleDrive-<drive-account-2>/我的云端硬盘` | `<drive-account-2>` | Google Drive 桌面客户端已登录 | 只读已验证（根目录 22 项）；harness 不应使用该个人盘 | — |
| **Google Colab CLI（ADC 模式）** | `colab --auth=adc ...` | 无 | Application Default Credentials (`~/.config/gcloud/application_default_credentials.json`) | **不可用**（ADC 文件不存在，报 `DefaultCredentialsError`） | 否（需用户执行 ADC 登录） |
| **Google Drive REST API v3** | `https://www.googleapis.com/drive/v3/*` | `<colab-account>` | 见下方第 2 节 | **当前 403 不可用**（缺 scope 或缺启用 `drive.googleapis.com` 的 quota project） | 否（需用户启用 API / 授权） |
| **Colab VM 内挂载 Drive (`colab drivemount`)** | `colab drivemount -s <name> /content/drive` | `<colab-account>` | Colab `dfs_ephemeral` 凭据传播 | **源码核实需人工交互**（`automation.py:111-128` 首次/未授权时需浏览器确认并按 `/dev/tty` Enter；`colab skill` 明示不适合 agent） | **否**（`SKILL.md:57` 明确禁止 agent 交互调用） |
| **本机 `gcloud` / GCS / Vertex AI** | `/Users/hihi/google-cloud-sdk/bin/gcloud`（SDK `589.0.0`） | `<colab-account>`（默认项目 `<gcp-project-1>`，名下 5 个项目） | `gcloud auth login`（`~/.config/gcloud/credentials.db`） | **已登录可用**：3 个项目已启用 `storage.googleapis.com`（目前 0 个 bucket），`<gcp-project-5>` 已启用 `aiplatform.googleapis.com`；无 Drive 权限 | **是**（GCS / GCP CLI 均无交互） |
| **Antigravity 内置 Google 集成 / MCP / 插件** | `~/.gemini/config/mcp_config.json` 与 `~/.gemini/config/plugins/` | — | — | **无 Colab/Drive 集成**（MCP 仅配置了 `drawio`；插件为 `firebase`/`flutter`/`google_maps_platform`/`chrome-devtools`/`science` 等） | — |
| **其他第三方 CLI** | `rclone` / `gdrive` / `gdown` / `colab-cli` / `jupyter` | — | — | **均未安装** | — |

> **账号统一状态更新（15:15 复验；初版“账号分裂”结论已过时）**：初版报告（15:06）中“Colab 与本机 Drive 桌面端账号分裂”的结论**已过时**。用户已于 15:10 在 Google Drive for Desktop 登录 **`<colab-account>`**，当前主机上 **Google Colab CLI + `gcloud` + Google Drive 桌面挂载已统一到同一账号 `<colab-account>`**，并在 `sapper-harness-sandbox/` 完成读写校验。**安全边界补充（R4 讨论对齐）**：Google Drive 同步盘不具备受信隔离与事务原子性，**严禁存放秘密主种子、未解封主张批原始数据或权威结果账本**；仅作已批准公开/已退役产物的单向归档出口（详见 `r4-agy.md` §1.3）。

---

## 2. 认证方式与权限细节

### 2.1 `google-colab-cli 0.8.0`（OAuth2，当前生效）
- 入口：`/Users/hihi/.local/bin/colab` → `/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/colab`
- 凭据存储：macOS Keychain（`keyring.backends.macOS.Keyring`，service=`google-colab-cli`，username=`oauth_token`，含 `refresh_token`，每次过期可自动静默刷新）。
- 客户端 ID：`<colab-cli-oauth-client-id>`（内置 `colab_cli/oauth_config.json`）。
- 已授权 Scopes（经 `colab whoami` 实测确认）：
  - `openid`, `email`, `profile`, `userinfo.email`, `userinfo.profile`
  - `https://www.googleapis.com/auth/cloud-platform`
  - `https://www.googleapis.com/auth/colaboratory`
  - `https://www.googleapis.com/auth/drive.file`（仅能访问由该 OAuth 客户端创建的文件，且直接调 `drive.googleapis.com` 时 Google 要求带启用了 Drive API 的 `X-Goog-User-Project`）

### 2.2 `gcloud` CLI（当前生效，但无 ADC / 无 Drive）
- 当前账号：`<colab-account>`，默认项目：`<gcp-project-1>`。
- 可见 GCP 项目（5 个）：`<gcp-project-1>`、`<gcp-project-2>`、`<gcp-project-3>`、`<gcp-project-4>`、`<gcp-project-5>`。
- 实际 Token Scopes（经 `oauth2.googleapis.com/tokeninfo` 核实）：`openid`, `email`, `userinfo.email`, `cloud-platform`, `compute`, `appengine.admin`, `sqlservice.login`, `accounts.reauth`（**不含任何 `drive` 或 `colaboratory` scope**）。
- 5 个项目均**未启用** `drive.googleapis.com`；`<gcp-project-1>`、`<gcp-project-4>`、`<gcp-project-5>` 已启用 `storage.googleapis.com`（但均尚未创建 bucket）。
- ADC 文件 `~/.config/gcloud/application_default_credentials.json` **不存在**。

### 2.3 Google Drive for Desktop（本机挂载）
- 主挂载根路径（与 Colab 同号）：`/Users/hihi/Library/CloudStorage/GoogleDrive-<colab-account>/我的云端硬盘`
- 另一挂载根路径（个人账号，harness 不使用）：`/Users/hihi/Library/CloudStorage/GoogleDrive-<drive-account-2>/我的云端硬盘`
- 由 macOS FileProvider 扩展（`DFSFileProviderExtension`）与 `/Applications/Google Drive.app` 维持同步；本地进程以普通用户 `hihi` 即可按 POSIX 无交互读写。

---

## 3. 实际执行的命令与输出摘要

### 3.1 账号、配额与可用加速器查询（只读）
1. `colab whoami`
   - 输出：`Auth provider: oauth2 | Email: <colab-account> | Expires in: 59m`，含 `colaboratory` 与 `drive.file` scope。
2. `colab sessions` & `colab usage`
   - 初始输出：`No active sessions found on server.` / `Current balance: 2500.00 compute units` / `Usage rate: 0.00/hr` / `Active assignments: 0`。
3. 直连只读接口 `GET https://colab.research.google.com/tun/m/ccu-info?authuser=0`（复用 `colab_cli.auth.get_credentials(AuthProvider.OAUTH2)`）：
   ```json
   {
     "currentBalance": 2500,
     "consumptionRateHourly": 0,
     "assignmentsCount": 0,
     "eligibleGpus": ["H100", "G4", "A100", "L4", "T4"],
     "eligibleTpus": ["V6E1", "V5E1"]
   }
   ```
4. `colab --auth=adc whoami`
   - 输出：`DefaultCredentialsError: Your default credentials were not found.`

### 3.2 Google Drive 只读与沙箱读写验证
1. **本机 Google Drive for Desktop（`<colab-account>`，与 Colab 同号）**：
   - 只读列举：`ls -la "/Users/hihi/Library/CloudStorage/GoogleDrive-<colab-account>/我的云端硬盘"`
   - 结果：**成功**，原有 4 项条目：`Google AI Studio/`、`Opal/`、`alpha-note: 交互内容沉淀机制研究.gdoc`、`星域云：知识图谱版本控制与合并.gdoc`（均未触碰）。
   - 专用沙箱读写验证（遵循规则 4，仅写入新建 `sapper-harness-sandbox/`）：
     - 写入文件：`/Users/hihi/Library/CloudStorage/GoogleDrive-<colab-account>/我的云端硬盘/sapper-harness-sandbox/probe-20261125.json`（149 字节，纯合成探针 JSON，无任何仓库代码或论文）。
     - 读回校验：`shasum -a 256` = `f57a8177e5cbdc47900675fe232298f13aee55fac0a496f97148894805974d9e`，内容与写入完全一致。
2. **本机 Google Drive for Desktop（`<drive-account-2>`，仅只读）**：
   - `ls -la "/Users/hihi/Library/CloudStorage/GoogleDrive-<drive-account-2>/我的云端硬盘"` → 根目录共 22 项（含 `.`、`..`、`.DS_Store`），未做任何写入。
   - `df -h` 返回宿主机 APFS 分区 `/System/Volumes/Data`（`926Gi` 总 / `375Gi` 可用），**macOS FileProvider 不通过 POSIX `statvfs` 暴露云端 Drive 配额**。
3. **Drive REST API v3（`<colab-account>`）**：
   - 用 `gcloud` token 调 `GET /drive/v3/files?pageSize=5` → `HTTP 403 insufficientPermissions`（token 缺 Drive scope）。
   - 用 `colab-cli` OAuth2 token 调 `GET /drive/v3/about?fields=user,storageQuota` 与 `/drive/v3/files` → `HTTP 403 SERVICE_DISABLED`（`The drive.googleapis.com API requires a quota project... consumer: projects/<colab-cli-project-number>`）。
   - 用 `gcloud services list` 核实名下 5 个 GCP 项目 → 均未启用 `drive.googleapis.com`。
   - 因此 **`<colab-account>` 的云端 Drive 存储配额数值当前无法通过 API/POSIX 读取（未核实）**，但文件同步目录已完全打通。

### 3.3 Google Colab 实机验证（T4 GPU 长驻会话 + 文件收发 + SSH + CPU 一次性任务）
所有实测均使用隔离的 `--config <scratch>/colab_sessions*.json`，未修改用户默认 `~/.config/colab-cli/sessions.json`，未上传任何仓库源码或论文。

1. **T4 GPU 会话全流程验证**：
   - `colab --config <cfg> new -s sapper-probe-t4 --gpu T4` → `[colab] Session READY.`（约 10s 就绪）
   - `colab --config <cfg> status -s sapper-probe-t4` → `[sapper-probe-t4] gpu-t4-s-usw4a1-71vtu96tfeto | Hardware: T4 | Shape: Standard | Variant: GPU | Status: IDLE`
   - `colab --config <cfg> usage`（运行期）→ `Usage rate: 1.24/hr | Active assignments: 1`
   - `colab --config <cfg> exec -s sapper-probe-t4 -f <scratch>/colab_probe.py` 输出摘要：
     - Python / OS：`Python 3.13.16 [GCC 13.3.0]`，`Linux-6.6.159+-x86_64-with-glibc2.39`，工作目录 `/content`
     - 硬件资源：`2 vCPU`，RAM `13.3 GB`（可用 `12.1 GB`），`/content` 磁盘 `253.1 GB`（可用 `253.0 GB`）
     - GPU（`nvidia-smi`）：`Tesla T4, 15360 MiB, driver 580.82.07, compute_cap 7.5`
     - 预装编译与求解工具：`gcc`、`g++`、`cmake`、`uv`、`pip`、`git` 均有；Python 预装 `numpy 2.4.6`、`scipy 1.16.3`、`pandas 2.2.3`、`torch 2.14.1+cu130`、`jax 0.11.1`、`numba 0.64.0`、`cython 3.0.12`、**`pulp 4.2.0`**、**`cvxpy 1.6.7`**、**`highspy`**、**`pyomo 6.10.1`**、`networkx 3.7`（未预装 `ortools`、`gurobipy`、`cplex`、`cbc`/`glpsol` 独立命令；但可通过 `colab install` / `uv pip install` 秒装 `ortools` 等）。
   - **文件往返验证**：`colab upload` 上传合成测试文本 → VM 内 Python 读取并追加 `:roundtrip` 写回 `/content/probe_out.txt` → `colab download` 拉回本地校验内容完全一致（`sapper-harness-colab-probe-ok:roundtrip`）。
   - **非交互 SSH 验证**：`colab --config <cfg> ssh -s sapper-probe-t4 -- 'uname -a && nproc'` → 成功返回 `Linux 23d659f4aa56 6.6.159+ ... x86_64 GNU/Linux` 与 `2`（自动使用本机 `~/.ssh/id_ed25519`）。
   - **释放会话**：`colab stop -s sapper-probe-t4` → `[colab] Session terminated.`。

2. **CPU 一次性任务 runner 验证（`colab run`）**：
   - `colab --config <cfg> run -s sapper-probe-cpu <scratch>/cpu_probe.py --hello 42`
   - stdout（纯净脚本输出，无 CLI 杂讯）：
     ```
     argv: ['cpu_probe.py', '--hello', '42']
     python: 3.13.18 cpu_count: 2 platform: Linux-6.6.159+-x86_64-with-glibc2.39
     MemTotal:       13286932 kB
     ```
   - stderr：`Creating session` → `Session READY` → `Stopping session` → `Session terminated.`（自动建机、传参、执行、销毁）。

3. **清理与账单复核**：
   - 最终 `colab sessions` → `[colab] No active sessions found on server.`
   - 最终 `colab usage` → `Current balance: 2499.97 compute units | Usage rate: 0.00/hr | Active assignments: 0`（本次完整实测总计消耗 **`0.03` CU**）。

4. **实测捕获的关键网络稳定性问题（必须重视）**：
   - 实测中多次触发瞬态 TLS 握手断开：`requests.exceptions.SSLError: [SSL: UNEXPECTED_EOF_WHILE_READING]`（发生在 `colab stop`、`colab sessions`、`colab usage`、`colab run` 的 `assign` 阶段，约 20–40% 概率）以及一次 Jupyter WebSocket 连接瞬断（`WebSocketConnectionClosedException`）。
   - 核查 `colab_cli/client.py:285-303` 源码确认：`colab` 仅对 `_post_assignment` 的 `ReadTimeout`/`502`/`503`/`504` 做重试，**对 `SSLError` 及 `unassign`/`sessions`/`usage` 均不做重试**。第一次 `colab stop` 因 `SSLEOFError` 失败时，远端 T4 VM 仍保持活跃并持续计费，直到重试后才真正销毁！

---

## 4. 能力边界汇总

| 维度 | 已核实事实 / 边界 | 来源 |
|---|---|---|
| **可用算力类型** | CPU（Standard / `--high-mem`）、GPU（`T4`, `L4`, `G4`, `A100`, `H100`，其中 T4/A100/CPU 等支持 `--high-mem`）、TPU（`V5E1`, `V6E1`） | `/tun/m/ccu-info` 实测 + `colab_cli/client.py:65-97` |
| **已实测机器规格** | CPU Standard：`2 vCPU / 13.3 GB RAM`；**CPU High-RAM（`--high-mem`，R4 补充实测）**：`8 vCPU (AMD EPYC 7B12) / 53.5 GB RAM / 242.5 GB /content 磁盘 / 0.26 CU/hr`（单核 Python 约慢于本机 M5 Pro 2.84×）；T4 Standard：`2 vCPU / 13.3 GB RAM / 253 GB /content 磁盘 / Tesla T4 15.36 GB VRAM / 1.24 CU/hr`。L4/A100/H100 规格与费率未开机实测（**未核实**） | 实测（含 R4 探针） |
| **配额与计费** | 当前余额 **`2499.97` CU**；实测 T4 Standard 费率 **`1.24 CU/hr`**（仅 T4 即可跑 ~2000 小时）。并发 VM 上限由后端 HTTP 412 (`TooManyAssignmentsError`) 控制，具体上限值本次未压测（**未核实**） | `colab usage` 实测 + `client.py:297-298` |
| **会话时长与超时** | ① `colab exec`/`colab run` 默认**无输出空闲超时 `--timeout 30.0` 秒**（跑长计算必须传 `--timeout 0` 或定期 flush 日志）；② 同一 session 内多次 `colab exec` 共享同一个持久化 Jupyter kernel 状态；③ 后端最长单会话存活时长与空闲回收阈值（Colab Pro/Pro+ 通常最高 12–24h，具体以账号策略为准）本次未长时间实测（**未核实**） | `colab_cli/runtime.py:200-209` + `run --help` |
| **无人值守执行能力** | **Colab 侧 100% 支持无人值守**：`new`/`run`/`exec`/`install`/`upload`/`download`/`ssh -- CMD`/`stop` 均非交互；且支持 `--config <path>` 为并行 agent 隔离会话状态文件。但 `colab auth` 与 `colab drivemount` 为人工交互命令，**不可无人值守** | 源码核实 + 本次实测 |
| **文件进出路径与体积限制** | ① `colab upload/download`（`contents.py:57-94`）仅支持**单文件**、整文件读入内存 base64 JSON 单次 PUT/GET（无分块、不支持目录），仅适合轻量脚本/小 JSON/结果汇总；② `colab ssh -s <name> -- '<cmd>'` 支持管道流式传输（如 `tar czf - | colab ssh ... -- 'tar xzf - -C /content/work'`），适合整个代码目录、多文件实验产物与较大数据（受 SSH 并发连接数限制，过多会返 429）；③ 本地 Google Drive 桌面目录（`<colab-account>`，与 Colab 同号）已验证可直接 POSIX 读写同步，云端归档路径畅通；若需在 Colab VM 侧无人值守直传超大文件，优先用 GCS Signed URL 而非交互式 `drivemount` | `contents.py:57-96` + `SKILL.md:56` + 本次实测 |
| **如需解锁用户级 Drive API / ADC** | **不阻断当前 Colab 算力与本地 Drive 归档使用**；仅当后续希望通过 REST API 查询云端配额或让远端程序直接调 Drive API v3 时，需用户本人执行下述交互命令（见第 4.1 节） | 本次诊断 |

### 4.1 可选：需要用户本人操作才能解锁的额外能力（非阻塞）
由于用户已在 Google Drive for Desktop 登录 `<colab-account>`，**本机 Drive 同步通道已与 Colab 账号统一**。仅当后续希望进一步启用 Drive REST API v3（如程序化查询云端配额）或改用 ADC 认证时，才需要用户本人执行以下命令（agent 不得代做）：
1. **在选定 GCP 项目（例如 `<gcp-project-1>`）启用 Drive API**（需项目 Owner/Editor 确认）：
   ```bash
   /Users/hihi/google-cloud-sdk/bin/gcloud services enable drive.googleapis.com --project=<gcp-project-1>
   ```
2. **签发带 Colab + Drive scope 的本机 ADC**（会打开浏览器交互授权，并把 quota project 绑到 `<gcp-project-1>`）：
   ```bash
   /Users/hihi/google-cloud-sdk/bin/gcloud auth application-default login \
     --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory,https://www.googleapis.com/auth/drive.file
   /Users/hihi/google-cloud-sdk/bin/gcloud auth application-default set-quota-project <gcp-project-1>
   ```

---

## 5. 给算法研发 Agent-Harness 的接入建议

基于本次实测结果，建议 harness 把 Colab/Drive 封装为一个极薄的、可审计的“远程实验执行层（Compute & Artifact Bridge）”：

1. **算力层首选 `colab` CLI，不要用交互式 `drivemount` / `repl`**：
   - **批量/无状态实验**（如跑 27 个算例 × 10 次随机种子、消融实验、敏感性分析）：用 `colab new -s <exp-id> [--gpu ...|--high-mem]` 建立专用算力会话，一次性 `tar | colab ssh -- 'tar ...'` 推入代码与固定算例集，再跑多进程/多 GPU 批处理脚本，完成后 `colab ssh -- 'tar czf - ...'` 拉回结果包并 `colab stop`。相比每次 `colab run` 重复开/关机，可省去建机与装包开销，也避免 `colab upload` 的单文件 base64 限制。
   - **短平快单脚本验证**（如单算例 sanity check、单元测试）：直接 `colab run --timeout 0 --config <run_cfg> ...`，借其退出码透传与自动停机特性防泄漏。
   - **并行 agent 隔离**：每个 worker 必须传独立 `--config <run_dir>/colab-sessions.json` 和唯一 `-s <exp_id>`，禁止多个并行 worker 争抢 `~/.config/colab-cli/sessions.json`。

2. **必须加一层“防抖重试 + 孤儿 VM 回收”包装器（对应 sapper 的 watchdog）**：
   - 针对本机实测高频出现的 `SSLEOFError` / `WebSocketConnectionClosedException`，所有 `colab` 命令（尤其是 `new`/`stop`/`sessions`/`upload`/`download`）必须经统一包装脚本执行：带指数退避重试（例如最多 5 次）与幂等校验。
   - 针对 `colab exec`/`colab run` 默认 30s 无输出超时，统一加 `--timeout 0` 并要求实验脚本每隔 ≤30s 输出一行结构化进度（JSONL 心跳，含 `instance_id`/`seed`/`iter`/`best_obj`/`elapsed_s`）。
   - **强制资金安全（CU 护栏）**：在 watchdog 循环中定期调用 `colab sessions` 与 `colab usage`；超过单实验墙钟预算或所属 worker 已死亡的远端 assignment 必须强制 `colab stop`（带重试直至 `sessions` 确认消失），防止因 `SSLEOFError` 遗留孤儿 A100/H100 烧光 2500 CU。

3. **数据与产物通道分层（Colab + Drive 同号闭环）**：
   - **层 A（本机工作区 + Git / `.sapper/`）**：代码、算法配置、实验清单（manifest）、轻量指标汇总（`metrics.json`/`summary.csv`）和 fact-graph 留在本地，天然可 diff、可追溯。
   - **层 B（Colab VM `/content/work/<run_id>/`）**：临时计算沙箱；通过 `colab ssh` tar 流式同步代码包入、拉回完整结果归档（原始运行日志、最优解调度表、收敛曲线数据、图表）。
   - **层 C（持久化云盘归档：同账号 Drive Desktop / 可选 GCS；严禁存秘密与权威账本）**：
     - 现成单向归档方案：仅对**已脱敏、已签署或已退役并批准公开**的报告、表格、图表与复算归档包，校验 SHA256 后单向复制到 `/Users/hihi/Library/CloudStorage/GoogleDrive-<colab-account>/我的云端硬盘/sapper-harness-sandbox/`（或正式归档子目录）。**秘密主种子、未解封主张批、权威账本与签发密钥必须留在宿主本地受信目录，严禁进入同步盘**；
     - 高吞吐开发产物方案（M2+ 若跑大规模 GPU 模型权重）：在 `<gcp-project-1>` 下新建一个专用 GCS bucket（`storage.googleapis.com` 已启用），本机用 `gcloud storage cp`，VM 侧用短期最小权限签名 URL（Signed URL，无需交互式 `colab auth`）直接上传下载。

4. **CPU 密集型 vs GPU 密集型实验的机型路由**：
   - 组合优化/启发式/MILP（如 Ding et al. 2024 的 BGA / 精确求解对照）主要是 CPU + 内存密集型：优先验证并路由到 **CPU `--high-mem`**（多核大内存、低 CU 费率）或本机多核，而非盲目开 GPU 烧配额；
   - 深度学习 / GNN / DRL / JAX 向量化进化算法实验：按规模路由到 `T4`（`1.24 CU/hr`，开发验证）→ `L4` / `A100` / `H100`（正式训练与大规模评估）。
