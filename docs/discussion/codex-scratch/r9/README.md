# R9 独立复验

从本目录运行，仅读 schema-v3，写本目录。

```sh
PY=/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python
"$PY" -IB probe.py
"$PY" -IB protocol.py
"$PY" -IB audit.py
```

probe.py 按 v3.1 文字改自 R8 独立探针；先写 computed.json，再读 33 个 expect 写 comparison.json。protocol.py 独立从 §9 实现收件、关闭、选取：先写 protocol-computed.json，再比对发布向量；链路重放以捕获事件、协议、外部时钟/运行身份及已签 verdict 为输入。比较结果在 protocol-comparison.json、chain-computed.json 和 chain-comparison.json。

audit.py 是盲验结束后的新增合同测试，会调用参考附件的公开函数作黑盒对照；不读取参考判定器或构造脚本的实现。attacks/ 和 audit-results.json 是新增场景及观测。补充协议样例 proposed-10-equal-time 不属于发布包。upstream-checks.txt 是在独立临时目录复制并运行原发布脚本的日志；本地非生产探针并不启动求解器、云端作业或真的冻结进程树。
