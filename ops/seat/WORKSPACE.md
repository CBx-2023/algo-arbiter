# host_restricted 工作区

建户脚本预设的 `/Users/<seat>` 是持久的私有 HOME，权限 0700。将 seat@2 的 `workspace` 登记为 **`/Users/Shared/sapper-lab-workspaces/<seat>`**。它由席位 UID 和专属主组持有，模式 2750。主用户是该组的成员，能遍历源码目录并读取文件。另一席位无权穿越。

登录 shell 从新建 HOME 的私有 `.zshenv` 取得 `umask 0027`；直接启动 CLI 时，启动方应在切换到该工作区后执行 `umask 0027` 再 exec。普通新文件得到 0640，新目录得到对专组可读、可穿越的权限。编辑器以 0600 保存的源码需要由席位在工作区内显式授予组读权限。守护进程遇到权限不足返回 `workspace_unreadable`。OAuth 与席位凭据保存在私有 HOME。

## 用已领取并开始的验收卡检查

为本次检查单独签发具有 `freeze`、`dev.run`、有效 catalog 输入和至少一个运行名额的 `freeze_receipt` 卡。席位在工作区根目录准备一个自包含的 Python 源文件，模式 0640。在私有 HOME 内准备一个席位属主、0600 的 JSON 文件，填入下列字段：

```json
{"seat_id":"seat-alg-2","generation":1,"token":"<seat credential>","task_id":"Workspace-check","revision":1,"attempt":1,"file":"solver.py","catalog":"<approved catalog digest>","instance":"<catalog member digest>","request_key":"workspace-check-1"}
```

以席位用户运行 `verify_seat_isolation.sh`，沿用该脚本的各路径参数，另传 `--probe-config <该 JSON 文件的绝对路径>`。脚本先执行文件系统与端点检查，再通过席位 socket 冻结指定文件，独立重算其 bundle 摘要，最后接纳同一文件的一次 `dev.run`。原样重试复用相同请求键。需要验证容器求解和判定时，按返回的 ID 轮询 `dev.result`。

## Linux 可复跑夹具

在仓库根目录使用本地 `sapper-lab-solver:v1` 镜像：

```sh
deps=$(mktemp -d)
uv pip install --target "$deps" --python-platform aarch64-unknown-linux-gnu \
  --python-version 3.12 --only-binary :all: jsonschema==4.26.0 psutil==7.2.2
chmod 755 "$deps"
SEAT_LINUX_DEPS="$deps" sh ops/seat/test_workspace_fixture.sh
```

无网容器内两个席位各自拥有 0700 HOME 和独立 2750 工作区，以本人的有效 UID/令牌提交 0640 源文件。普通守护进程接纳冻结和开发运行，夹具逐一核对二者绑定同一 bundle。容器内的 Docker 端点是返回 HTTP 503 的权限夹具，宿主 Docker socket 始终在隔离环境之外；本项的预期终态为 `infra_failure`。生产 Docker 求解的成功路径由 `lab/daemon/tests/test_dev_socket.py` 覆盖。
