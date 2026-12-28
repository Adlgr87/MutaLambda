# MutaLambda CI evidence — change summary

Branch: `team/mutalambda/ci-evidence`.
Base: `main` at `e49c4de7767297f331d8da7fc1f508eccb6e6489`.

## What changed

- Replaced nonexistent test-directory commands with the real pytest tree and
  the standalone fast serial E2E harness.
- Unified suite installation on `uv sync --locked --extra cli --extra uast
  --extra dev`.
- Replaced the misleading GPU/CPU matrix with `CPU Quality and Evidence`; the
  GPU job is explicitly skipped because no CUDA runner is configured.
- Added blocking Ruff and Black gates over tracked Python files, plus a scoped
  mypy gate for evidence tooling.
- Added JUnit output to the E2E harness and public evidence summaries for PR
  Gate, Python package, CPU quality and optimization workflows.
- Added `scripts/verify.sh` as the single local verification command.
- Added a real benchmark CLI with seed, repetitions, hardware, device, units and
  raw samples; retained `PHASE6_OUT` compatibility.
- Fixed the empty-token estimate contract, MicroVM interpreter mounts and N1
  AST re-parsing uncovered by the baseline.
- Kept PR #40 and issue #35 untouched and documented as separate P2 work.

## Measured result

| Metric | Before | After |
|---|---:|---:|
| Pytest passed / total | 1106 / 1123 | 1156 / 1165 |
| Pytest failed | 8 | 0 |
| Pytest skipped | 9 | 9 |
| Fast E2E | 3 scenarios, no JUnit | 3 JUnit cases passed |
| Combined pytest + E2E | not measured | 1159 / 1168 passed |
| Coverage (`muta_lambda`, `muta_ext`, `cli`) | 60.5172 % | 60.51 % |
| Pytest duration with coverage | 103.72 s | 30.68 s (local final audit) |
| Full `scripts/verify.sh` | not measured | 41 s, exit 0 (local final audit, Python 3.11) |
| Black compliant tracked Python files | 234 / 347 | 352 / 352 |

The test universe differs by 42 new regression-contract cases. Evidence
parsing deduplicates rerun attempts and reconciles logical tests with JUnit
suite counters. Coverage has no invented floor. Detailed commands, failures,
repairs, benchmark methodology and the public CI rounds are in
`docs/team/AUDIT.md`.

## Limitations

- GPU performance is **NO MEDIDO**; no CPU result is labelled GPU.
- Repository-wide mypy and broader Ruff rule cleanup remain pre-existing debt;
  the mandatory lint gate preserves the previous hard-error classes and mypy is
  explicitly scoped.
- The N1 latency test keeps its 1 ms product budget and 5 ms wall sanity limit,
  but measures an uninstrumented child after warmup to exclude coverage tracer
  overhead.
- Remote CI links for the final SHA are published in the pull request body and
  checks; no run from an earlier SHA is used as final evidence.
