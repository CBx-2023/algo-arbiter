# WP5 · 一致性套件（Claude）

- **做了什么**：把 Codex R10 的独立实现（`probe.py` 判定、`protocol.py` 收件 / 选取 / 链路重放）收进 `conformance/probe/`。除两行路径（规范位置、输出位置）外逐字复制；输出写到被忽略的 `out/`，或写到 `LAB_OUT` 指定的目录。
- **CI**：`ci/check.sh` 从 3 步扩展为 4 步：第 4 步运行独立实现，并检查它没有引用 `ding_m0_ref.py` / `build_examples.py`（独立性约束）。
- **验证**：`PY=.venv/bin/python ci/check.sh` 退出码 0；独立实现精确匹配 33/33，协议向量 14/14，链路 7 个对象逐字段相等，3 份判定签名都能验证。
- **以后**：任何对规范的改动，都必须让两个实现同时通过；独立实现由 Codex 维护。
