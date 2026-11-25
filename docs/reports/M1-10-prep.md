# M1-10 准备 · 每席位一个组

两个真实 Linux 席位 UID 均在普通守护进程下通过隔离验收。守护进程属于两个席位组，运行 UID 为 21000，内核报告有效 capabilities 为 0。它保留两个 socket 的文件属主，分别设置不同属组和 `0660`。重启后两名席位均可用自己的令牌执行 `task.list`。macOS 本轮只运行了建户脚本的打印模式；真实建户、重新登录及该机的席位验收由用户按 D-006 安排。

## 部署接口

- [建户脚本](../../ops/seat/create_seat_user.sh) 的默认行为是打印。输入为操作员短名、席位短名和未占用的 UID/GID，可用 `--group` 指定私有组名。应用时检查名称、数字 ID、已有主组用户和 HOME 路径。遇到同名或部分完成的账户会停止，保留已有状态供操作员检查。打印出的命令用于审阅；用户决定应用时，使用脚本的 `--apply` 入口以保留这些检查。
- 目标是一个隐藏的普通用户，专用主组、`0700` 持久 HOME，操作员可用 sudo 进入席位完成一次性登录。脚本不授予 staff/admin 成员关系，并核对有效组。主用户加入席位组后应重新登录，从新会话启动 daemon，使其进程组列表反映新成员关系。[部署前提与 D-006 分工](../ops/m1-10-prereqs.md)
- daemon 的 `--sockets` 指向操作员 HOME 之外的独立目录，推荐 `/Users/Shared/sapper-lab-seats`，属主为操作员、权限 `0711`。席位凭已知文件名穿越该目录。管理端点保持 `0600`。生产 `seat.register` 可携带数值 `socket_gid`；host_restricted 的 UID 与主 GID 取自登记的 `os_user`，显式传入的值均须匹配。GID 随世代写入批准记录和凭据，服务仍逐次核对内核对端 UID、端点、令牌和世代。原有 `--test-same-uid` 的单用户测试端点保持 `0600`。
- 旧批准若只有 UID，正常模式启动时会报告待迁移席位，保留管理员端点。操作员可登记下一世代，批准私有组和新的共享 socket 路径；旧令牌失效。旧端点原在主目录内的情况已有回归测试。

## Linux 容器验收

两名席位使用不同 UID 和不同主 GID。临时容器的 root 仅负责布置账户及测试环境，守护进程和测试监听器均以普通操作员身份运行。Docker 端点使用已经由操作员连接并确认存活的 Unix 监听器，权限为 `0755`。宿主 Docker socket 未映射进容器，因此这里验证的是操作系统对该权限布局的访问控制；真实 Mac Docker Desktop 端点要在建户后再测。

| 核对项 | 席位 A | 席位 B |
|---|---|---|
| 席位 UID / 主 GID | 21001 / 22001 | 21002 / 22002 |
| 重启后的 socket 属主 UID / 属组 GID / 权限 | 21000 / 22001 / 0660 | 21000 / 22002 / 0660 |
| 自己的 socket 及工作区创建、写入、读回和删除临时文件 | 通过 | 通过 |
| 读取、穿越操作员主目录和 L0（四项） | 均为 EACCES | 均为 EACCES |
| 连接 Docker 测试端点、另一席位端点 | 均为 EACCES | 均为 EACCES |
| 本人持其他席位令牌、操作员持正确席位令牌 | 均被 daemon 拒绝 | 均被 daemon 拒绝 |

[席位验收脚本](../../ops/seat/verify_seat_isolation.sh) 的八项检查每席均为 8/8。把可穿越目录下的他席路径替换为不存在的端点时，脚本报告 `FAIL … (ENOENT)` 并退出 1；只有权限拒绝才算隔离通过。运行前由操作员确认目标目录与端点存在、服务正在监听。席位侧无法区分不可穿越目录内的子路径是否存在。

macOS 建户后，将脚本放在席位能执行且由操作员控制的位置；以席位身份使用可访问的 Python 3 运行。按实际登记值提供以下参数：

```text
verify_seat_isolation.sh --seat-user SEAT --main-home OPERATOR_HOME --l0 L0_DIR \
  --docker-socket DOCKER_SOCK --other-socket OTHER_SEAT_SOCK \
  --own-socket SEAT_SOCK --workspace SEAT_WORKSPACE
```

这些是任务卡列出的宿主文件和 socket 检查。卡级动词和令牌授权另由 daemon 的真实 socket 测试覆盖；OAuth 登录和网络出口不在本次实测中。

### 在干净工作树复跑 Linux 样本

在仓库根目录使用项目的 Linux/arm64 镜像。依赖安装到临时目录，容器里的账户及组随容器退出而清除。

```sh
deps=$(mktemp -d)
uv pip install --target "$deps" --python-platform aarch64-unknown-linux-gnu \
  --python-version 3.12 --only-binary :all: jsonschema==4.26.0
chmod 755 "$deps"
docker run --rm --network none --user 0:0 --cap-drop ALL \
  --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add DAC_OVERRIDE \
  --security-opt=no-new-privileges --tmpfs /tmp:rw,mode=1777 \
  -v "$PWD/lab:/app/lab:ro" -v "$PWD/docs/design/d3:/app/docs/design/d3:ro" \
  -v "$PWD/ops/seat:/app/ops/seat:ro" -v "$deps:/deps:ro" \
  -e PYTHONPATH=/app:/deps -w /app sapper-lab-solver:v1 sh -eu -c '
for tuple in fixtureop:21000 fixturea:21001 fixtureb:21002; do
  name=${tuple%:*}; number=${tuple#*:}; gid=$((number+1000))
  groupadd -g "$gid" "$name"
  useradd --no-log-init -M -u "$number" -g "$name" "$name"
done
usermod -a -G fixturea,fixtureb fixtureop
exec python -B -m lab.daemon.tests.uid_check'
```

## macOS 建户计划 · 原始打印输出

在本机运行以下命令，退出 0。示例姓名与数字 ID 用于审阅，实际应用时由脚本检查是否可用。输出共 36 行，SHA-256 为 `57e0badb9032c77117bc85c2db0475c53e5f68fce42ea2716d66945293931310`。脚本及输出均通过 `bash -n`；本次未执行打印出的 sudo 命令。

```sh
ops/seat/create_seat_user.sh --operator laboperator --seat labseat1 --uid 55101 --gid 55101
```

```text
# macOS seat provision · PRINT ONLY
# Serialize local seat allocations; the lock is under the root-owned run directory.
/usr/bin/sudo /bin/mkdir -m 0700 /private/var/run/sapper-lab-seat-provision.lock
# Create the shared endpoint directory exclusively under /Users/Shared.
/usr/bin/sudo /bin/mkdir -m 0711 /Users/Shared/sapper-lab-seats
# Remove inherited ACLs before handing the endpoint directory to the operator.
/usr/bin/sudo /bin/chmod -N /Users/Shared/sapper-lab-seats
# Let the unprivileged daemon create and clean up seat sockets.
/usr/bin/sudo /usr/sbin/chown -h laboperator /Users/Shared/sapper-lab-seats
# Create the dedicated local group with the chosen unused primary GID.
/usr/bin/sudo /usr/sbin/dseditgroup -o create -n . -i 55101 labseat1_grp
# Create the new seat user in the local directory node.
/usr/bin/sudo /usr/bin/dscl . -create /Users/labseat1
# Hide the seat account from the login window.
/usr/bin/sudo /usr/bin/dscl . -create /Users/labseat1 IsHidden 1
# Assign the seat its dedicated primary group.
/usr/bin/sudo /usr/bin/dscl . -create /Users/labseat1 PrimaryGroupID 55101
# Record the private persistent seat HOME.
/usr/bin/sudo /usr/bin/dscl . -create /Users/labseat1 NFSHomeDirectory /Users/labseat1
# Set the seat login shell for operator-mediated interactive setup.
/usr/bin/sudo /usr/bin/dscl . -create /Users/labseat1 UserShell /bin/zsh
# Keep password login disabled; the operator can enter the seat using sudo.
/usr/bin/sudo /usr/bin/dscl . -create /Users/labseat1 Password \*
# Create a fresh HOME accessible only to its owner.
/usr/bin/sudo /bin/mkdir -m 0700 /Users/labseat1
# Clear inherited HOME ACLs while the directory is still owned by root.
/usr/bin/sudo /bin/chmod -N /Users/labseat1
# Assign the private HOME to the selected seat UID and GID.
/usr/bin/sudo /usr/sbin/chown -h 55101:55101 /Users/labseat1
# Give the prepared local seat its unused numeric UID.
/usr/bin/sudo /usr/bin/dscl . -create /Users/labseat1 UniqueID 55101
# Allow the daemon operator to set the group of this seat socket without root.
/usr/bin/sudo /usr/sbin/dseditgroup -o edit -n . -a laboperator -t user labseat1_grp
# Release the root-owned allocation lock.
/usr/bin/sudo /bin/rmdir /private/var/run/sapper-lab-seat-provision.lock
# After applying, start a fresh operator login and check id -G before launching the daemon.
```

## 集成 CI

在 main@1a3f742 与实现提交 61cc4b0 的干净合并目录重跑 Linux 双席位验收与 macOS 打印，并执行 `PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python bash ci/check.sh`，退出 0。30 项 daemon 测试全部通过，冻结判定 33/33、协议向量 14/14、M0 C1–C7 全部通过，251 个冻结文件校验一致。合并目录的打印输出与上文逐字节相同。
