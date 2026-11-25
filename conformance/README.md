# Conformance: second, independent implementation

`probe/` is Codex's independent judge + protocol replay (R10), written only from the spec text.
CI runs it against the frozen goldens; it must agree exactly with the reference (33/33 cases, 14/14 protocol vectors, chain field-wise equal).
It must never import or read `spec/schema-v3/ding_m0_ref.py` or `build_examples.py`; `ci/check.sh` greps for that.
