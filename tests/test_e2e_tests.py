"""Focused contracts for the standalone E2E harness."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests import e2e_tests


@pytest.mark.parametrize(("serial", "expected_workers"), [(True, 1), (False, None)])
def test_run_e2e_wires_serial_to_sandbox_workers(monkeypatch, serial, expected_workers):
    observed_workers = []

    class FakeAgent:
        def __init__(self, config, **kwargs):
            observed_workers.append(getattr(config, "sandbox_workers", None))

        def run(self, task):
            return SimpleNamespace(code="def compute_sum(n):\n    return sum(range(n))\n")

        def get_metrics(self):
            return {"best_score_history": [0.0]}

    monkeypatch.setattr(e2e_tests.core, "MutaLambdaAgent", FakeAgent)

    e2e_tests.run_e2e(
        llm_mode="good",
        fast=True,
        use_archive=False,
        serial=serial,
    )

    assert observed_workers == [expected_workers]
