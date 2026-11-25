# D2 schema 评审样例

这组文件只验证 D2 的字段设计。JSON 对象均为 UTF-8、键排序、紧凑格式，无尾随换行；为读取方便可用 `python3 -m json.tool <文件>`。没有修改 D2，也未把建议的新字段混入样例。

从本目录重放：

```sh
python3 -B make_cases.py
/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python -B probe.py
```

第一步复用上级目录 check_a.py 对项目根目录 PDF 的 Poppler 提取，取 A.1 矩阵及 A.2 的工序号、设备号与工时。第二步所用解释器已有 jsonschema，其他装有该库的 Python 3 亦可执行。两步都只在本目录产出数据。probe.py 中的 Draft 2020-12 profile 是对 D2 字段示意的局部转写，没有上游发布的正式 schema。探针以断言校对本组封闭案例，不可用于判任意提交。

| Schedule 文件前缀 | Instance | Rules | 裁判应见 |
|---|---|---|---|
| app.single | app | single | 732 tick，单运费、J1 和 V1 分开进批 |
| app.units | app | units | 760 tick，每道 CP 与 A.2 一致 |
| g11.none | g11 | g11.none | 24 tick，中间批 V1 在批结束时释放 |
| g11.single_transfer | g11 | g11.single_transfer | 25 tick，中间批 V1 运回后才允许第二批进场 |
| overlap | overlap | single | J1.1 和 J2.1 加工占用重叠 |
| blocked | overlap | single | 加工互不重叠，但前件尚未运走 |

每项对应一份 .schedule.json 与 .verdict.json。规则和实例以实际内容摘要引用。verdict 的 receipt 是演示用摘要，未签名。非法例是为了隔离离散机约束的子问题，两份作业路线均无批工序；若实验生成器规定每条路线必经批机一次，应在该生成配置层单独校验。其余假设及校验范围见 r6-codex.md。
