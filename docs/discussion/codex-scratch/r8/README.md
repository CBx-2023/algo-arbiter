# R8 独立复验

在本目录运行。使用本机已有环境，无需启动 Docker、Colab 或 tmux。

```sh
PY=/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python
"$PY" -IB probe.py
"$PY" -IB experiments.py
"$PY" -IB blackbox.py
```

- probe.py 仅使用 v3 文字、发布的 schema 和输入数据。先写完 25 例的 computed.json，再读取 expect，产生 comparison.json。按违反列表的多重集合精确比较；单条的 refs 保序，字段的存在性和 null 均区分。注册错误以代码列表比对。
- experiments.py 在独立侧生成新的调度输入、运行规格、收据/配额模型，结果在 experiment-results.json。攻击均为调度合同的离线一致性测试。时间线 JSON 记录两种可能的执行历史，不是实际 freezer 或文件系统测量。
- blackbox.py 是**盲验结束后**的黑盒分歧定位；仅调用发布附件的方法，不读其实现、不回写 golden 或独立探针。post-blind-reference.json 存黑盒输出。
- supplied-checks.txt 是在临时副本运行三个随附脚本的输出。重建样例需要能找到上轮 fixture（仅复制 schema-v3 到空目录时会缺 codex-scratch/r7/attacks）；直接运行 probe.py 不依赖构造脚本或旧版样例。
