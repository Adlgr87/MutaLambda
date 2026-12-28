# MutaLambda CI evidence plan

Base: `main` at `e49c4de7767297f331d8da7fc1f508eccb6e6489`.
Branch: `team/mutalambda/ci-evidence`.

## In scope

1. Measure the base SHA in an isolated, locked Python 3.11 environment and keep
   the real failures in `docs/team/AUDIT.md`.
2. Use the real test tree everywhere: `pytest tests/ --ignore=tests/e2e_tests.py`
   and `python tests/e2e_tests.py --fast --serial`.
3. Use one locked installation command with the `cli`, `uast` and `dev` extras in
   jobs that run the suite.
4. Rename the CPU-only workflow and remove the fake GPU matrix. GPU remains an
   explicit, visible skip until a CUDA runner is available.
5. Publish JUnit, coverage XML/JSON, benchmark JSON, logs and a job summary from
   PR Gate, Python package and the optimization pipeline. Preserve artifacts
   with `if: always()` and keep permissions read-only.
6. Give `bench_phase6.py` a real CLI with seed, generations, population,
   repetitions, JSON output and honest hardware metadata. Keep `PHASE6_OUT` as a
   compatibility fallback.
7. Make formatting and hard-error lint blocking over tracked Python files, with
   no `|| true` in mandatory gates.
8. Add `scripts/verify.sh` as the single reproducible local command and document
   its outputs and exit semantics.
9. Open a PR to `main`, wait for checks on the final SHA and record public run
   and artifact links.

## Explicitly out of scope

- PR [#40](https://github.com/Adlgr87/MutaLambda/pull/40): still OPEN and
  `CONFLICTING` at HEAD `567c5a3`. It must be reviewed/rebased in a separate
  change, with temporary JSON removed and its GPU report rerun. This branch does
  not cherry-pick, merge or modify it.
- Issue [#35](https://github.com/Adlgr87/MutaLambda/issues/35): package/root
  reorganization remains a separate plan with compatibility shims and import
  regression tests. No files are moved here.
- Evolutionary semantics, financial behaviour, public APIs and scientific
  calibration.
- Any coverage floor. The measured baseline is recorded first; adding a floor is
  a follow-up decision, not an invented gate in this PR.

## Delivery gates

- `scripts/verify.sh` exits non-zero on a failed mandatory gate.
- JUnit totals reconcile as passed + failed + errors + skipped.
- Coverage XML and JSON are parseable and state the exact source universe.
- Benchmark JSON records command, seed, repetitions, hardware, units and raw
  samples.
- CI artifacts are uploaded even after failures.
- Matrix evidence validation requires every expected Python-version label.
- No workflow or mandatory step uses `|| true` or `continue-on-error`.
- Only tracked files are linted/formatted; generated environments and reports
  are excluded.
- GPU absence is reported as skipped/NO MEDIDO, never as a CPU speedup.

## Execution status

- P0-1 test inventory: complete; workflows, testing guide and deployment helper
  use the real tree and standalone E2E harness.
- P0-2 locked installation: complete; suite jobs use the same locked `cli`,
  `uast` and `dev` extras.
- P0-3 CPU/GPU honesty: complete; the CPU-only workflow replaced the misleading
  GPU matrix and the GPU job is explicitly skipped.
- P1-1 public evidence: implemented locally; JUnit, coverage XML/JSON, benchmark
  JSON, job summaries and always-uploaded artifacts are wired into PR Gate,
  Python package, CPU quality and optimization workflows.
- P1-2 benchmark CLI: complete; real flags, seed, hardware, raw samples and
  units are emitted, with legacy environment fallback retained.
- P1-3 blocking quality gates: complete; Ruff and Black run over tracked Python
  files without silenced failures.
- P2 PR #40 and issue #35: deferred exactly as described above.

Remote CI verification is recorded in the pull request after the final SHA is
pushed. Round 1 on SHA `805a41a` failed on MicroVM interpreter/security-probe
issues and partial-summary handling; round 2 on SHA `44e8235` exposed an
inverted network-probe assertion and a test memory limit that could mask
candidate load failures. The fixes and local 3.10/3.11/3.12 green runs are
recorded in `docs/team/AUDIT.md`.
