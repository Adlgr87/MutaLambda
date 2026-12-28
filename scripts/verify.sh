#!/usr/bin/env bash
# Reproduce the mandatory MutaLambda CPU quality and evidence gates.
# Functions are invoked indirectly through run_gate/trap.
# shellcheck disable=SC2329
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON_VERSION="${PYTHON_VERSION:-3.11}"
ARTIFACTS="$ROOT/artifacts"
rm -rf "$ARTIFACTS"
mkdir -p "$ARTIFACTS/junit" "$ARTIFACTS/benchmark" "$ARTIFACTS/evidence" "$ARTIFACTS/smoke"

command -v uv >/dev/null 2>&1 || {
  echo "uv is required: https://docs.astral.sh/uv/" >&2
  exit 2
}

echo "== Locked environment (Python $PYTHON_VERSION) =="
uv sync --locked --extra cli --extra uast --extra dev --python "$PYTHON_VERSION"

status=0
started=$SECONDS

run_gate() {
  local name="$1"
  shift
  echo
  echo "== $name =="
  if "$@"; then
    echo "[PASS] $name"
  else
    echo "[FAIL] $name" >&2
    status=1
  fi
}

ruff_gate() {
  git ls-files -z '*.py' | xargs -0 uv run --locked ruff check --config pyproject.toml
}

black_gate() {
  git ls-files -z '*.py' | xargs -0 uv run --locked black --check
}

type_gate() {
  uv run --locked mypy --follow-imports=skip --ignore-missing-imports \
    scripts/evidence_summary.py bench_phase6.py tests/e2e_tests.py
}

pytest_gate() {
  uv run --locked python -m pytest tests/ --ignore=tests/e2e_tests.py -q \
    --tb=short --junitxml="$ARTIFACTS/junit/pytest.xml" \
    --cov=muta_lambda --cov=muta_ext --cov=cli \
    --cov-report=xml:"$ARTIFACTS/coverage.xml" \
    --cov-report=json:"$ARTIFACTS/coverage.json" \
    --cov-report=term-missing:skip-covered
}

e2e_gate() {
  uv run --locked python tests/e2e_tests.py --fast --serial \
    --junit "$ARTIFACTS/junit/e2e.xml"
}

smoke_gate() {
  uv run --locked python mutalambda_cli.py --help || return 1
  uv run --locked python universal_parser.py examples/target.py \
    -o "$ARTIFACTS/smoke/uast.json" || return 1
  uv run --locked python invariant_detector.py "$ARTIFACTS/smoke/uast.json" \
    -o "$ARTIFACTS/smoke/invariants.lock" --source examples/target.py || return 1
  uv run --locked python evolve.py --uast "$ARTIFACTS/smoke/uast.json" \
    --profile enterprise --generations 3 --population 8 --seed 42 || return 1
  uv run --locked python regression_gate.py --help || return 1
  uv run --locked python certify.py --help
}

benchmark_gate() {
  uv run --locked python bench_phase6.py --generations 5 --population 4 \
    --islands 2 --reps 3 --parse-iters 20000 --seed 42 \
    --json "$ARTIFACTS/benchmark/phase6.json"
}

finalize() {
  local code=$?
  trap - EXIT
  echo
  echo "== Evidence summary =="
  if uv run --locked python scripts/evidence_summary.py \
    --label "scripts/verify.sh / Python $PYTHON_VERSION" \
    --junit "$ARTIFACTS/junit/pytest.xml" \
    --junit "$ARTIFACTS/junit/e2e.xml" \
    --coverage-json "$ARTIFACTS/coverage.json" \
    --coverage-xml "$ARTIFACTS/coverage.xml" \
    --benchmark "$ARTIFACTS/benchmark/phase6.json" \
    --allow-missing --fail-on-missing \
    --output "$ARTIFACTS/evidence/summary.json"; then
    echo "[PASS] Evidence summary"
  else
    echo "[FAIL] Evidence summary" >&2
    status=1
  fi
  echo
  echo "== Verification finished =="
  echo "duration_seconds=$((SECONDS - started))"
  echo "exit_code=$status"
  if [[ $code -ne 0 ]]; then
    status=$code
  fi
  exit "$status"
}
trap finalize EXIT

run_gate "Ruff hard-error lint (tracked Python files)" ruff_gate
run_gate "Black formatting (tracked Python files)" black_gate
run_gate "Scoped typecheck (evidence tooling)" type_gate
run_gate "Pytest with coverage and JUnit" pytest_gate
run_gate "Fast E2E with JUnit" e2e_gate
run_gate "CLI smoke" smoke_gate
run_gate "CPU benchmark JSON" benchmark_gate

exit "$status"
