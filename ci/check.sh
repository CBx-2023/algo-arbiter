#!/usr/bin/env bash
# Verify the frozen M0 baseline: manifest -> rebuild + all spec suites -> rebuild is byte-identical.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PY:-python3}"
case "$PY" in */*) PY="$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY")";; esac   # relative paths survive the cd below
"$PY" -c 'import jsonschema' 2>/dev/null || { echo "ci: need a Python with jsonschema; set PY=/path/to/python" >&2; exit 2; }
LOG="$(mktemp -d)/ci.log"
run() { "$@" >>"$LOG" 2>&1 || { echo "ci: FAILED: $*  (log: $LOG)" >&2; tail -40 "$LOG" >&2; exit 1; }; }
cd "$ROOT/spec"
echo "[1/4] frozen files match FREEZE.sha256"
shasum -a 256 -c --quiet FREEZE.sha256
echo "[2/4] rebuild schemas and examples, run all spec suites"
cd schema-v3
run "$PY" -IB make_schemas.py
run "$PY" -IB build_examples.py
run "$PY" -IB negative_tests.py
cd ..
echo "[3/4] rebuild is byte-identical to the frozen baseline"
shasum -a 256 -c --quiet FREEZE.sha256
echo "[4/4] independent implementation agrees (conformance/probe)"
cd "$ROOT/conformance/probe"
if grep -nE "ding_m0_ref|build_examples" probe.py protocol.py | grep -v "^[^:]*:[0-9]*:#" ; then echo "ci: independence violated: probe references the reference implementation" >&2; exit 1; fi
LAB_OUT="$(mktemp -d)" run "$PY" -IB probe.py
LAB_OUT="$(mktemp -d)" run "$PY" -IB protocol.py
grep -E "exact matches|vectors|chain" "$LOG" | tail -3
cd "$ROOT/spec"
echo "ci: OK ($(wc -l < FREEZE.sha256 | tr -d ' ') frozen files)"
