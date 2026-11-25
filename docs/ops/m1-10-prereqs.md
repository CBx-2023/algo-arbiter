# M1-10 前提：host_restricted 席位在 macOS 上的落地（草案，M1-9b 之后启动）

D3 §2 的 `host_restricted` 席位，需要一个专用 macOS 用户运行 OAuth 原生 CLI（例如 agy）。按 D-006，系统层面的改动由 Claude 准备脚本，用户用 `! sudo ...` 执行。下面是已查明的事实和尚待决定的事项。

## 已查明（2026-11-25，本机）
- 用户主目录 `drwxr-x---+ <user> staff`，`~/Projects` 为 `755`。**macOS 新建用户默认进 `staff` 组，能进入并读取主目录下大部分文件**。所以席位用户**不能**进 `staff` 组：要用 `dscl` 建一个独立的主组，不用 `sysadminctl` 的默认值。
- Docker socket `~/.docker/run/docker.sock` 为 `srwxr-xr-x`，其他用户没有写权限，连接会失败。`/var/run/docker.sock` 是指向它的符号链接。
- L0 目录都是 `0700`，席位用户读不到。

## 待决定（M1-10 开工时与 Codex 一起定）
1. **socket 属主**：守护进程以主用户身份运行，无权把 socket 的属主改成席位用户（Codex 在 Linux 容器里用 root + CAP_CHOWN 测的）。候选方案：
   - (a) 一个只负责创建 socket 的 root 小助手，用 launchd 托管，范围最小；
   - (b) 每个席位一个组，主用户加入该组，socket 设为 `0660 主用户:席位组`，再加守护进程用 `getpeereid` 核对对端 UID（已实现）；
   - (c) 守护进程以 root 运行（不考虑）。
   倾向 (b)：不需要常驻 root 进程，但主用户加组之后要重新登录一次。
2. **socket 目录的位置**：要放在主目录之外，例如 `/Users/Shared/sapper-lab-seats/`，属主是主用户，权限只开放穿越。
3. **一次性交互登录**：OAuth 原生 CLI 要在席位用户的持久 HOME 里交互登录一次（D3 v0.4 的 `home_policy`）。这一步只能由用户本人操作。

## 届时需要用户本人做的（预计 3 步）
1. 执行 Claude 准备好的建用户脚本（需要管理员密码）。脚本默认只打印将要执行的命令，加 `--apply` 才真正执行。
2. `sudo -u <席位用户> -i` 登录一次，完成 agy 的 OAuth。
3. 若采用方案 (b)：注销后重新登录一次，让主用户的组变更生效。

完成之后，由 Claude 以席位用户身份跑 D3 §11 的隔离清单，全部失败项都必须失败，才把席位投入使用。
