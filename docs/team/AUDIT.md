# MutaLambda CI evidence audit

Audit date: 2026-12-28. Scope: CI, test discovery, installation, benchmark
reproducibility and public evidence. Product layout and evolutionary semantics
are intentionally unchanged.

## Baseline identity

| Item | Observed value |
|---|---|
| Repository | `Adlgr87/MutaLambda` |
| Base branch | `main` |
| Base SHA | `e49c4de7767297f331d8da7fc1f508eccb6e6489` |
| Worker branch | `team/mutalambda/ci-evidence` |
| Initial worktree state | clean |
| `origin/main` at start | `e49c4de7767297f331d8da7fc1f508eccb6e6489` |
| Historical failing run | [49421496983](https://github.com/Adlgr87/MutaLambda/actions/runs/49421496983), 7 failed jobs and 1 skipped job at the base SHA |

The historical run is evidence of the pre-existing workflow defects, not a
local baseline. Its six matrix jobs referenced a legacy unit-test directory that
is absent from the tree; its coverage job reported collection errors. The
current local measurements below are the reproducible baseline.

## Environment

- Linux x86_64, Fedora 45 host.
- `uv 0.13.15`; project-local `.venv` created by `uv`.
- CPython 3.11.15 selected explicitly because the host default Python 3.14.9 is
  outside the audit's 3.10–3.12 target range.
- `rich 15.0.0`, tree-sitter 0.26.0 and the language packs were installed by the
  locked `cli` and `uast` extras.
- No global Python packages or global git/Orca configuration were changed.
- Bubblewrap 0.13.1 is installed on this host. Its presence exposes a local
  MicroVM environment limitation described below.

## Commands and measured results

All commands ran from the worktree root. Wall durations below are from
`/usr/bin/time`; pytest also prints its own duration.

### Locked installation

```sh
uv sync --locked --extra cli --extra uast --extra dev --python 3.11
```

Result: exit 0, 18.19 s, 158 packages resolved and 37 installed. This confirms
that the lock already contains the dependencies needed for collection.

### Pytest suite with coverage

```sh
uv run --locked python -m pytest tests/ --ignore=tests/e2e_tests.py -q \
  --tb=short --junitxml=artifacts/baseline/pytest.xml \
  --cov=muta_lambda --cov=muta_ext --cov=cli \
  --cov-report=xml:artifacts/baseline/coverage.xml \
  --cov-report=json:artifacts/baseline/coverage.json \
  --cov-report=term-missing:skip-covered
```

Result: exit 1. Pytest reported **1123 total = 1106 passed + 8 failed + 9
skipped**, 103.72 s; wall duration 107.32 s.

Failures:

1. `tests/test_llm_backend.py::test_estimate_tokens_approximate`: the existing
   contract expects an empty string to estimate one token, while
   `llm_backend._estimate_tokens("")` returns zero.
2. Six functional `tests/test_microvm_runner.py` failures. The uv interpreter is
   a symlink under `/home/adlg/.local/share/uv/python/...`, but the MicroVM binds
   only `.venv/bin` and system directories. Inside bubblewrap the symlink target
   is absent, producing `No such file or directory`. This is an environment and
   interpreter-mount defect, not a test-discovery problem; it is not hidden or
   skipped in the measured result.
3. `tests/test_tiered_evaluator.py::test_n1_baseline_passes_under_1ms`: 1.337 ms
   against the existing 1.0 ms budget under coverage instrumentation. The same
   test passed in a separate non-coverage invocation. The budget is not changed.

Coverage scope: `muta_lambda`, `muta_ext` and `cli`, matching
`pyproject.toml`. **60.5172 %** line coverage (6436 / 10635 statements). This is a
measurement, not a proposed floor.

### Fast E2E

```sh
uv run --locked python tests/e2e_tests.py --fast --serial
```

Result: exit 0, 2.77 s. All three pipelines (`good`, `bad`, `syntax_error`)
completed three generations and produced parseable solutions. The harness does
not emit JUnit and reports three pipeline scenarios rather than pytest cases.

### Existing benchmark invocation

```sh
PHASE6_OUT=artifacts/baseline/benchmark.json \
  uv run --locked python bench_phase6.py
```

Result: exit 0, 11.63 s. Default workload: 5 generations × 2 islands × 4
population, three repetitions, seed code embedded in the script. End-to-end
samples were 1.769, 1.544 and 1.399 s (mean 1.571 s). Parse-cache minimum was
88.862 µs/op raw versus 0.0869 µs/op warm. Checkpoint serialization used 480
individuals: JSON 766.92 KB / 9.107 ms; msgpack 5.43 KB / 2.420 ms.

The script did not accept the flags used by the old workflow
(`--num-generations`, `--population-size`, `--cpu-only`). It also omitted the
seed, hardware, command, units and raw samples for every component in its JSON.

### Lint and formatting

```sh
uv run --locked ruff check --config pyproject.toml \
  --select E9,F63,F7,F82 $(git ls-files '*.py')
uv run --locked ruff check --config pyproject.toml \
  --select E4,E7,E9,F $(git ls-files '*.py')
uvx black==24.10.0 --check --line-length 100 $(git ls-files '*.py')
```

Results:

- Existing hard-error Ruff selection (`E9,F63,F7,F82`): exit 0. This matches the
  error classes enforced by the old flake8 gate.
- Ruff's standard `E4,E7,E9,F` selection: exit 1, 527 findings, mostly unused
  imports and legacy shim import placement. This broader cleanup is not mixed
  into the CI repair.
- Black 24.10.0, line length 100, all 347 tracked Python files: exit 1; 113 files
  would be reformatted and 234 were already compliant. The old PR gate silenced
  this failure with `|| true`.

## Structural inventory

- 347 tracked Python files.
- 94 tracked files under `tests/`, including 58 `tests/test_*.py` files and
  additional files in subdirectories.
- Real pytest locations: root `tests/test_*.py`, `tests/integration/`,
  `tests/scientific/`, `tests/security/`, `tests/uast/`, `tests/uast2/` and
  `tests/benchmarks/`.
- E2E entry point: `tests/e2e_tests.py`.
- Four legacy directory names recorded in the master plan are absent from the
  tree; no workflow or documentation command may invoke them.

## Pre-existing remote state

- PR [#40](https://github.com/Adlgr87/MutaLambda/pull/40): OPEN,
  `CONFLICTING`, HEAD `567c5a3aeb6a8000d511de0f1c459954f036db23`.
- Issue [#35](https://github.com/Adlgr87/MutaLambda/issues/35): OPEN, package
  reorganization plan.
- `GPU Optimization Pipeline` was `disabled_inactivity` at audit time.

Neither PR #40 nor issue #35 is modified by this work.

## Post-fix verification

The same `scripts/verify.sh` command was run after the repairs on 2026-12-28:

```sh
./scripts/verify.sh
```

Result: exit 0, 41 s wall time on Python 3.11 in the final independent audit.
Ruff, Black (352 tracked Python files), the scoped mypy gate, pytest, E2E, CLI
smoke, benchmark and evidence validation all passed. The CI matrix also passed
on Python 3.10 and 3.12.

| Metric | Base measurement | Post-fix measurement |
|---|---|---|
| Pytest total | 1123 | 1165 |
| Pytest passed | 1106 | 1156 |
| Pytest failed | 8 | 0 |
| Pytest skipped | 9 | 9 |
| Fast E2E scenarios | 3 passed, no JUnit | 3 passed, JUnit emitted |
| Combined pytest + E2E | not measured | 1168 total, 1159 passed, 0 failed, 9 skipped |
| Coverage (`muta_lambda`, `muta_ext`, `cli`) | 60.5172 % (6436 / 10635) | 60.51 % (6436 / 10636) |
| Pytest duration with coverage | 103.72 s | 30.68 s (local final audit) |
| Full verification duration | not measured | 41 s, exit 0 (local final audit, Python 3.11) |
| Black tracked files compliant | 234 / 347 | 352 / 352 |
| Ruff hard-error selection | pass | pass |

The 42 additional pytest cases are the workflow, evidence, benchmark and
MicroVM regression contracts added by this change. Evidence parsing counts
logical tests and reconciles them with JUnit suite counters, so
`pytest-rerunfailures` attempts do not inflate the published totals. Coverage
is essentially unchanged; the one-statement difference comes from the repaired
benchmark and harness code entering the measured source universe. No coverage
floor was added.

Final local Python 3.11 benchmark evidence used seed 42, three repetitions, 5
generations, 2 islands, population 4 and 20,000 parse iterations. End-to-end
samples were 1.260, 1.348 and 1.227 s (mean 1.278 s). Raw parse minimum was
49.92 µs/op versus 0.0518 µs/op warm. Checkpoint JSON was 255.6 KB / 5.182 ms
and compressed msgpack 5.4 KB / 1.427 ms. The corrected benchmark measures one
serialization per repetition; the baseline script accidentally appended three
JSON documents to one buffer before reporting its size, so baseline and final
JSON byte counts are not directly comparable.

### Repairs uncovered by the baseline

- `llm_backend._estimate_tokens("")` now returns the one-token minimum required
  by its existing test contract.
- `MicroVMRunner` now mounts resolved virtual-environment and base interpreter
  prefixes read-only, executes the resolved interpreter, sets `PYTHONHOME` to
  the resolved base prefix, and passes only read-only site-package paths through
  `PYTHONPATH`. The root is remounted read-only after mount points are created.
  This fixes uv/setup-python symlink failures on Python 3.10–3.12 without adding
  a writable host bind. The regression test failed before the fix and the full
  MicroVM test file passes afterwards on all three local interpreters.
- N1 API fingerprinting and the initial candidate parse now reuse the existing
  AST parse cache. The latency contract keeps its 1 ms product budget and 5 ms
  wall sanity limit, but times an uninstrumented child process after warmup so
  coverage tracer overhead is not mistaken for product latency. The test failed
  under baseline coverage instrumentation and passes afterwards without
  changing either threshold.
- Mandatory pytest commands no longer use blanket reruns. Besides being
  unnecessary after the fixes, reruns were duplicated as extra JUnit cases and
  made totals disagree with pytest's final summary.

### Remote CI round 1

The first public run on SHA `805a41a` is
[52294063820](https://github.com/Adlgr87/MutaLambda/actions/runs/52294063820).
It exposed three issues not visible in the initial local environment:

- Python 3.10 could not locate `encodings` inside the MicroVM because the uv
  base-prefix symlink was used as `PYTHONHOME`. The resolved prefix fixes it.
- Python 3.11/3.12 MicroVM security assertions produced false positives: the
  filesystem probe wrote only inside the private sandbox root, and the network
  probe targeted a fixed port instead of a controlled localhost listener. The
  tests now assert the actual security properties: no host marker file is
  created, and a listener started by the test cannot be reached from the
  isolated network namespace.
- When pytest failed, later E2E/benchmark steps did not run and the summary
  step rejected missing files. Summary generation now records partial evidence
  with `--allow-missing`; final evidence validation still fails on missing
  files with `--fail-on-missing`.

The Docker image, Semgrep and cubic checks passed in that round. CodeRabbit was
skipped and the GPU job remained explicitly skipped.

### Remote CI round 2

The second public run on SHA `44e8235` is
[52307845159](https://github.com/Adlgr87/MutaLambda/actions/runs/52307845159).
The only remaining test failure was `test_microvm_blocks_network_egress`. The
candidate correctly reported `BLOCKED`, but the assertion incorrectly required
`result.passed` to be false; the test case expects `0` on a blocked connection,
so a correct sandbox produces a passing evaluation. The assertion now requires
a passing evaluation, correctness 1.0 and the `BLOCKED` marker.

The same review found that the 128 MiB test limit could raise `MemoryError`
while importing `socket` on some interpreters, causing a false-positive
"function not found" result. The filesystem and network probes now use 256 MiB
and assert that the candidate actually executed. The evaluation wrapper also
includes candidate load errors in structured diagnostics. No isolation gate was
relaxed and no privileged CI container was added.

## Baseline limitations

- No GPU was available. GPU performance is **NO MEDIDO**; CPU results are never
  labelled GPU, and the GPU workflow job is explicitly skipped.
- Broader Ruff rules and repository-wide mypy still have pre-existing debt. The
  mandatory Ruff gate preserves the old flake8 hard-error classes; mypy is scoped
  to the new evidence tooling. Neither limitation is hidden by a silent gate.
- The coverage run includes instrumentation overhead and is not directly
  comparable in duration with a non-coverage CI job. The N1 performance contract
  is therefore timed in an uninstrumented child after warmup.
- Historical self-reported counts from PR #40 are not used as baseline evidence.
