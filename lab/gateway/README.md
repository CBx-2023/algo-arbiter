# D-010 模型网关

网关服务在持久、私有的 `--state` 下使用 WP1 账本。一个部署中的所有真实席位、签发器和网关进程必须共用这一目录，以便累计全局 1,000,000 token。使用 D3 的 `--daemon-l0` 检查已批准的当前席位、模型、世代、凭据、审批有效期、工作卡段和卡/席位硬限额。撤销 D3 凭据或替换世代会使对应的网关凭据失效；一张卡签发多个凭据仍共用额度。

`python -m lab.gateway issue` 将随机网关凭据写入调用者指定的新文件（0600）。`serve` 只向固定的官方 HTTPS Chat Completions 路径转发，显式关闭思考模式，关闭重定向、代理环境和自动重试。`serve-fake` 用内置测试凭据，只接受指定的本地假服务。请求为 OpenAI 形状的纯文本 `POST /v1/chat/completions`，需要 Bearer 网关凭据、`model=deepseek-flash` 和显式 `max_tokens`；另可提供 `temperature` 及 `Idempotency-Key`。重用已接纳的请求键返回 409，避免再次发起可能计费的调用。网关不缓存回答正文。

## 硬预算的计量口径

上游 I/O 前，按“每段内容的 UTF-8 字节数与 NFKD 分解后字节数取较大值 + 每段 128 + 全请求 1024 + max_tokens”预留。该口径针对当前白名单模型的纯文本 system/user/assistant 对话。公开编码器在非思考模式将每段内容加入一次，使用固定角色、开始、结束和轮次标志。公开 tokenizer 使用无规范化、无前置空格的 byte-level BPE；从字节合并成 token 只会减少数量。网关拒绝原生 tools、媒体、搜索、输出模板、前缀续写和额外消息字段，输出上限由上游执行。这个推导依赖供应方遵守其文本编码与 max_tokens 契约。换模型或扩大消息类型前应重审上界。[DeepSeek V4.1 提示编码器](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash/blob/dba1be0a40aa45a94ad051997016db3960a90277/encoding/encoding.py) · [官方 tokenizer](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash/blob/dba1be0a40aa45a94ad051997016db3960a90277/tokenizer.json) · [DeepSeek usage 说明](https://api-docs.deepseek.com/quick_start/token_usage/)

卡段、席位和全局三重检查在跨进程锁内完成，确认预留已落账才调用供应方。正常结束时以 API 返回的 prompt/completion/total 三项整数确认实际用量，释放余额；缓存命中的输入同样包含在 prompt_tokens。响应丢失、使用量缺失或发送后进程中断时，全部未确定额度继续占用，重启后也不会自动退款。若供应方报告任一类别超出预留，记录实际值并停止该部署后续接纳。

`report --state DIR` 输出每次接纳及实际或未确认占用，`audit --state DIR --key-file FILE [--log-file FILE] [--stdin-log]` 在网关内扫描自己的落账与日志并仅输出检查结果。可用 `--stdin-log` 经管道逐块扫描容器日志，处理跨块字节串，输出结果及计数字节。假上游自检改为 `--fake-key`。请求、回答、Authorization、原始幂等键和上游错误正文不写账本或 HTTP 访问日志。真实 key 只由服务凭受限文件权限加载；账本中供应方标识为 SHA-256 的前 8 位。

D-010 补充 4 的轮次上限在同一接纳锁内核对。每条 `gateway-reservations` 计一轮，包括旧格式、在途及用量未确认的请求；转发前被拒绝的请求不占轮次。席位按 seat_id 跨世代、跨卡段合计；卡段按当前事件中的 revision/attempt 和已发布卡摘要计数。服务重派同一版本时继续读取原始卡的 max_turns，并从新的 attempt 计算该段用量。B18c 的每段 24 轮、同席累计最多 48 轮取自 D3 批准记录；重启、换凭据和重派均保留已耗 token 的席位与全局统计。`report` 的 `admitted_turns` 包含未确认的预留。
