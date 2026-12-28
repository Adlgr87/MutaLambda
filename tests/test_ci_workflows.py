"""Contracts for the repaired CI workflows and local verification entry point."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = (
    ".github/workflows/mutalambda-pr-gate.yml",
    ".github/workflows/python-package.yml",
    ".github/workflows/cpu-quality.yml",
    ".github/workflows/mutalambda-optimization-pipeline.yml",
)
LEGACY_PATHS = ("tests/unit/", "tests/e2e/", "tests/stress/", "tests/ablation/")


def _load_workflow(path: str) -> dict:
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


def _walk_steps(job: dict):
    for step in job.get("steps", []):
        yield step


@pytest.mark.parametrize("path", WORKFLOWS)
def test_workflow_has_read_only_permissions_and_no_silenced_gates(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    workflow = _load_workflow(path)
    assert workflow["permissions"] == {"contents": "read"}
    assert "|| true" not in text
    assert "continue-on-error" not in text
    for legacy in LEGACY_PATHS:
        assert legacy not in text


@pytest.mark.parametrize("path", WORKFLOWS)
def test_workflow_uploads_evidence_even_after_failure(path):
    workflow = _load_workflow(path)
    uploads = []
    for job in workflow["jobs"].values():
        uploads.extend(
            step
            for step in _walk_steps(job)
            if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        )
    assert uploads
    assert all(step.get("if") == "always()" for step in uploads)


@pytest.mark.parametrize("path", WORKFLOWS)
def test_pytest_steps_use_real_inventory_and_locked_install(path):
    workflow = _load_workflow(path)
    for job in workflow["jobs"].values():
        runs = "\n".join(str(step.get("run", "")) for step in _walk_steps(job))
        if "pytest tests/" in runs:
            assert "--ignore=tests/e2e_tests.py" in runs
            assert "uv sync --locked --extra cli --extra uast" in runs
            assert "--junitxml=" in runs
            assert "--cov-report=json:" in runs


@pytest.mark.parametrize("path", WORKFLOWS)
def test_workflow_has_summary_and_final_evidence_validation(path):
    workflow = _load_workflow(path)
    assert "evidence" in workflow["jobs"]
    all_runs = "\n".join(
        str(step.get("run", "")) for job in workflow["jobs"].values() for step in _walk_steps(job)
    )
    assert "scripts/evidence_summary.py" in all_runs
    assert "--aggregate-dir downloaded --fail-on-failures --fail-on-missing" in all_runs
    for path in (".github/workflows/cpu-quality.yml", ".github/workflows/python-package.yml"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert text.count("--expected-label") == 3


def test_gpu_job_is_explicitly_skipped_and_cpu_workflow_replaced_old_name():
    assert not (ROOT / ".github/workflows/gpu-optimization.yml").exists()
    workflow = _load_workflow(".github/workflows/cpu-quality.yml")
    gpu = workflow["jobs"]["gpu-benchmark"]
    assert gpu["if"] == "${{ false }}"
    assert "no CUDA runner configured" in gpu["name"]
    text = (ROOT / ".github/workflows/cpu-quality.yml").read_text(encoding="utf-8")
    assert "pip install torch" not in text
    assert "--index-url https://download.pytorch.org/whl/cpu" not in text


def test_verify_script_is_executable_and_has_real_gates():
    path = ROOT / "scripts/verify.sh"
    assert os.access(path, os.X_OK)
    text = path.read_text(encoding="utf-8")
    assert "uv sync --locked --extra cli --extra uast --extra dev" in text
    assert "pytest tests/ --ignore=tests/e2e_tests.py" in text
    assert "tests/e2e_tests.py --fast --serial" in text
    assert "bench_phase6.py" in text
    assert "|| true" not in text
    for legacy in LEGACY_PATHS:
        assert legacy not in text


def test_verify_script_cleans_artifacts_before_writing_evidence():
    text = (ROOT / "scripts/verify.sh").read_text(encoding="utf-8")
    cleanup = 'rm -rf "$ARTIFACTS"'
    create = 'mkdir -p "$ARTIFACTS/junit"'
    assert cleanup in text
    assert create in text
    assert text.index(cleanup) < text.index(create)


def test_testing_guide_and_deploy_script_have_no_legacy_paths():
    for path in ("docs/testing_guide.md", "scripts/deploy_validation.sh"):
        text = (ROOT / path).read_text(encoding="utf-8")
        for legacy in LEGACY_PATHS:
            assert legacy not in text
