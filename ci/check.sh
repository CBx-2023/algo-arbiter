#!/usr/bin/env bash
# Verify the frozen M0 baseline: manifest -> rebuild + all spec suites -> rebuild is byte-identical.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PY:-python3}"
case "$PY" in */*) PY="$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY")";; esac   # relative paths survive the cd below
"$PY" -c 'import jsonschema' 2>/dev/null || { echo "ci: need a Python with jsonschema; set PY=/path/to/python" >&2; exit 2; }
LOG="$(mktemp -d)/ci.log"
[ -f "$ROOT/deps/sapper/lib/sapper.py" ] || { echo "ci: deps/sapper submodule missing; run: git submodule update --init deps/sapper" >&2; exit 2; }
run() { "$@" >>"$LOG" 2>&1 || { echo "ci: FAILED: $*  (log: $LOG)" >&2; tail -40 "$LOG" >&2; exit 1; }; }
cd "$ROOT/spec"
echo "[1/5] frozen files match FREEZE.sha256"
shasum -a 256 -c --quiet FREEZE.sha256
echo "[2/5] rebuild schemas and examples, run all spec suites"
cd schema-v3
run "$PY" -IB make_schemas.py
run "$PY" -IB build_examples.py
run "$PY" -IB negative_tests.py
cd ..
echo "[3/5] rebuild is byte-identical to the frozen baseline"
shasum -a 256 -c --quiet FREEZE.sha256
echo "[4/5] independent implementation agrees (conformance/probe)"
cd "$ROOT/conformance/probe"
if grep -nE "ding_m0_ref|build_examples" probe.py protocol.py | grep -v "^[^:]*:[0-9]*:#" ; then echo "ci: independence violated: probe references the reference implementation" >&2; exit 1; fi
LAB_OUT="$(mktemp -d)" run "$PY" -IB probe.py
LAB_OUT="$(mktemp -d)" run "$PY" -IB protocol.py
grep -E "exact matches|vectors|chain" "$LOG" | tail -3
echo "[5/5] dataset releases verify; unit tests of lab packages, exact solvers and the generator"
cd "$ROOT"
run "$PY" -B -m lab.dataset verify tiny-v1 --lock packages/scheduling/tiny-v1.lock.json
run "$PY" -B -m lab.dataset verify tiny-v1.1 --lock packages/scheduling/releases.lock.json
for d in $(find lab -name "test*.py" -not -path "*/__pycache__/*" -exec dirname {} \; | sort -u); do
  run "$PY" -B -m unittest discover -s "$d" -p "test*.py"
  printf "     %-20s %s\n" "$d" "$(grep "^Ran " "$LOG" | tail -1)"
done
grep -E "^OK tiny-v1" "$LOG" | tail -2
# MVP line A: in its container the seat edits BGA code, dev.runs it, freezes; the auditor accepts (fake upstream, Docker).
SEAT_DEPS="${SEAT_LINUX_DEPS:-}"
[ -n "$SEAT_DEPS" ] || { [ -d "$HOME/.sapper-lab/linux-deps/jsonschema" ] && SEAT_DEPS="$HOME/.sapper-lab/linux-deps"; } || true
if [ -z "$SEAT_DEPS" ]; then
  SEAT_DEPS="$(mktemp -d)"
  run uv pip install --target "$SEAT_DEPS" --python-platform aarch64-unknown-linux-gnu --python-version 3.12 \
    --only-binary :all: jsonschema==4.26.0 psutil==7.2.2
  chmod 755 "$SEAT_DEPS"
fi
MVP_SEAT_DOCKER=1 SEAT_LINUX_DEPS="$SEAT_DEPS" run "$PY" -B -m unittest lab.mvp.tests.test_seat_phase lab.agents.lite.tests.test_docker_pilot
printf "     %-20s %s\n" "MVP seat (Docker)" "$(grep "^Ran " "$LOG" | tail -1)"
# Line P2: the pi seat image is built explicitly here (cached when unchanged; never implicitly mid-run, D-015),
# then real pi drives the fake tool-call upstream through the gateway, the card and acceptance.
run "$PY" -B -m ops.seat.pi.build
grep "^BUILT sapper-lab-pi-seat" "$LOG" | tail -1 | sed 's/^/     /'
MVP_SEAT_DOCKER=1 SEAT_LINUX_DEPS="$SEAT_DEPS" run "$PY" -B -m unittest lab.mvp.tests.test_pi_seat_docker
printf "     %-20s %s\n" "pi seat (Docker)" "$(grep "^Ran " "$LOG" | tail -1)"
# End-to-end studies through the real CLI: pi and lite straight through, pi SIGKILLed after derivation and resumed.
MVP_SEAT_DOCKER=1 SEAT_LINUX_DEPS="$SEAT_DEPS" run "$PY" -B -m unittest lab.mvp.tests.test_e2e_fake
printf "     %-20s %s\n" "MVP e2e pi+lite" "$(grep "^Ran " "$LOG" | tail -1)"
# MVP-B: the loop above already runs lab/mvp/tests (holdout evaluation via Runner + DockerBackend).
# Fail closed if its suites are missing or import nothing, rather than running them twice.
for t in test_holdout_eval_unit test_holdout_eval_docker; do
  [ -f "$ROOT/lab/mvp/tests/$t.py" ] || { echo "ci: FAILED: MVP-B suite lab/mvp/tests/$t.py missing" >&2; exit 1; }
done
run "$PY" -B -c 'import unittest, sys; s = unittest.defaultTestLoader.loadTestsFromNames(["lab.mvp.tests.test_holdout_eval_unit", "lab.mvp.tests.test_holdout_eval_docker"]); sys.exit(0 if s.countTestCases() >= 15 else 1)'
echo "     MVP-B holdout eval: unit + Docker suites present and run with lab/mvp/tests above"
run "$PY" -B -m unittest discover -s conformance/enumerator -p "test_*.py"
run "$PY" -B -m unittest conformance.cpsat.test_exact
run "$PY" -B -m unittest conformance.mip.test_model
echo "     exact solvers: enumerator + CP-SAT + MIP unit tests passed"
run "$PY" -B -m unittest discover -s packages/scheduling/generator/tests -p "test*.py"
printf "     %-20s %s\n" "generator" "$(grep "^Ran " "$LOG" | tail -1)"
GEN="$(mktemp -d)/sample_54"
run "$PY" -B -m packages.scheduling.generator.cli --out-dir "$GEN"
diff -r -x __pycache__ "$GEN" packages/scheduling/generator/sample_54 >>"$LOG" 2>&1 || { echo "ci: FAILED: sample_54 does not regenerate byte-identically (log: $LOG)" >&2; exit 1; }
echo "     generator: sample_54 (54 instances) regenerates byte-identically"
run "$PY" -B -m unittest packages.scheduling.derived.appendix.test_expand
echo "     appendix-derived: ER-1 at q=3 reproduces the published Appendix A instance byte for byte"
run "$PY" -B -m unittest discover -s packages/scheduling/derived/fig8/tests -p "test*.py"
printf "     %-20s %s\n" "fig8 digitizer" "$(grep "^Ran " "$LOG" | tail -1)"
run "$PY" -B -m unittest discover -s packages/scheduling/derived/paper_tables/tests -p "test*.py" -t .
printf "     %-20s %s\n" "paper tables" "$(grep "^Ran " "$LOG" | tail -1)"
run "$PY" -B -m unittest discover -s solvers/bga/tests -p "test*.py"
printf "     %-20s %s\n" "solvers/bga" "$(grep "^Ran " "$LOG" | tail -1)"
run "$PY" -B -m unittest discover -s solvers/baselines/tests -p "test*.py" -t .
printf "     %-20s %s\n" "solvers/baselines" "$(grep "^Ran " "$LOG" | tail -1)"
run "$PY" -B -m unittest discover -s runners/colab/tests -p "test*.py"
printf "     %-20s %s\n" "runners/colab" "$(grep "^Ran " "$LOG" | tail -1)"
run "$PY" -B -m unittest discover -s conformance/review-wp9 -p "test*.py"
printf "     %-20s %s\n" "review-wp9 (Codex)" "$(grep "^Ran " "$LOG" | tail -1)"
run "$PY" -B -m unittest discover -s conformance/review-m0 -p "test*.py"
printf "     %-20s %s\n" "review-m0 (agy)" "$(grep "^Ran " "$LOG" | tail -1)"
run "$PY" -B -m unittest discover -s conformance/review-m0-sandbox -p "test*.py"
printf "     %-20s %s\n" "review-m0-sandbox" "$(grep "^Ran " "$LOG" | tail -1)"
run "$PY" -B -m unittest discover -s conformance/review-daemon -p "test*.py"
printf "     %-20s %s\n" "review-daemon (agy)" "$(grep "^Ran " "$LOG" | tail -1)"
run "$PY" -B conformance/review-holdout/ci.py
printf "     %-20s %s\n" "review-holdout" "$(grep "^review-holdout: " "$LOG" | tail -1 | cut -d" " -f2-)"
(cd docs/design/d3 && run "$PY" -IB make_d3.py)
echo "     D3 v0.5.2 draft: schemas regenerate, examples valid, negatives rejected, authorize + event-chain cases pass"
M0OUT="$(mktemp -d)/m0"
run "$PY" -B -m lab.cli m0 accept --out "$M0OUT"
echo "     M0 acceptance C1-C7: PASS (report: $M0OUT/report.md)"
cd "$ROOT/spec"
echo "ci: OK ($(wc -l < FREEZE.sha256 | tr -d ' ') frozen files)"
