# R7 独立复审工件

从本目录运行（原 schema-v2 只读）：

```sh
/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python -IB probe.py
/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python -IB cases.py
```

probe.py 只读发布的 schema 和数据。先推导实际状态、目标、诊断，再载入 expect，完整结果保存到 golden-results.json。已知 g11-rebind 的匹配值为 false，因为规范允许两种 C5 引用而 expect 指定了一种。脚本成功退出表示本次比较执行完成，不代表该差异已消除。

cases.py 重建 attacks/ 下的 11 个独立调度场景及 7 个运行期/编码对象，汇总到 attack-results.json。运行期边界样例只验证结构能否通过，未伪造签名、启动 Runner 或修改系统配置。探针只针对本轮输入语义进行离线复算，不是生产解析器或调度系统。
