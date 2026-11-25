# R10 签字复验

从本目录运行。前两个脚本只依赖发布的数据、JSON Schema 和本地独立实现；先保存实际结果，后读取 expect。第三个脚本在盲验完成后才调用发布函数作黑盒对照，不读取参考判定器或构造脚本的实现。

```sh
PY=/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python
"$PY" -IB probe.py
"$PY" -IB protocol.py
"$PY" -IB signoff.py
```

comparison.json 和 protocol-comparison.json 是逐项比对；chain-comparison.json 是正常链路比较；signoff-results.json 含候选原始字节重算、无效关闭、绑定反例和重建结果。attacks/ 的 JSON 只记录如何重组演示链中已有的已签名对象或改变受信预期，不修改原对象。

freeze-files.sha256 列出规范与整个 schema-v3/ 发布目录（不含解释器缓存）的逐文件摘要，相对路径从 agents/harness-design/ 计算。迁移时可以在含相同相对路径的目录运行 `shasum -a 256 -c /path/to/freeze-files.sha256`。清单 SHA-256 固定在签字报告内。
