#!/usr/bin/env bash
# Verify the frozen M0 baseline: manifest -> rebuild + all spec suites -> rebuild is byte-identical.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PY:-python3}"
"$PY" -c 'import jsonschema' 2>/dev/null || { echo "ci: need a Python with jsonschema; set PY=/path/to/python" >&2; exit 2; }
LOG="$(mktemp -d)/ci.log"
run() { "$@" >>"$LOG" 2>&1 || { echo "ci: FAILED: $*  (log: $LOG)" >&2; tail -40 "$LOG" >&2; exit 1; }; }
cd "$ROOT/spec"
echo "[1/3] frozen files match FREEZE.sha256"
shasum -a 256 -c --quiet FREEZE.sha256
echo "[2/3] rebuild schemas and examples, run all spec suites"
cd schema-v3
run "$PY" -IB make_schemas.py
run "$PY" -IB build_examples.py
run "$PY" -IB negative_tests.py
cd ..
echo "[3/3] rebuild is byte-identical to the frozen baseline"
shasum -a 256 -c --quiet FREEZE.sha256
echo "ci: OK ($(wc -l < FREEZE.sha256 | tr -d ' ') frozen files)"
