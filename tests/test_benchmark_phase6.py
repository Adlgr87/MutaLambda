"""Contract tests for the reproducible Phase 6 benchmark CLI."""

from __future__ import annotations

import json

import pytest

import bench_phase6


def _checkpoint_result():
    return {
        "total_individuals": 2,
        "MSGPACK_THRESHOLD": 256,
        "json": {
            "samples_seconds": [0.001],
            "mean_seconds": 0.001,
            "sizes_bytes": [100],
            "mean_bytes": 100,
        },
        "msgpack": None,
    }


def test_cli_accepts_legacy_aliases():
    args = bench_phase6.build_parser().parse_args(
        ["--num-generations", "2", "--population-size", "3", "--cpu-only"]
    )
    assert args.generations == 2
    assert args.population == 3
    assert args.cpu_only is True


def test_cli_rejects_unknown_flags():
    with pytest.raises(SystemExit):
        bench_phase6.build_parser().parse_args(["--not-a-real-flag"])


@pytest.mark.parametrize("flag", ["--reps", "--generations", "--population", "--parse-iters"])
def test_cli_rejects_non_positive_workloads(flag):
    with pytest.raises(SystemExit):
        bench_phase6.build_parser().parse_args([flag, "0"])


def test_main_writes_complete_cpu_json(tmp_path, monkeypatch):
    output = tmp_path / "benchmark.json"
    monkeypatch.setattr(bench_phase6, "bench_end_to_end", lambda **kwargs: ([1.0], 1.0, 1.0))
    monkeypatch.setattr(
        bench_phase6,
        "bench_parse_cache",
        lambda *args, **kwargs: {
            "raw_ast_parse": {
                "samples_seconds_per_op": [0.0001],
                "min_seconds_per_op": 0.0001,
            },
            "cached_cold": None,
            "cached_warm": None,
            "has_cache": False,
        },
    )
    monkeypatch.setattr(
        bench_phase6, "bench_checkpoint_serialization", lambda reps: _checkpoint_result()
    )
    monkeypatch.setattr(
        bench_phase6,
        "_hardware_info",
        lambda: {
            "device": "cpu",
            "accelerator_used": False,
            "cuda_available": False,
            "cpu_count": 2,
        },
    )

    exit_code = bench_phase6.main(
        [
            "--generations",
            "1",
            "--population",
            "2",
            "--islands",
            "1",
            "--reps",
            "1",
            "--parse-iters",
            "10",
            "--seed",
            "7",
            "--json",
            str(output),
        ]
    )
    assert exit_code == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["benchmark"] == "phase6"
    assert payload["seed"] == 7
    assert payload["repetitions"] == 1
    assert payload["hardware"]["device"] == "cpu"
    assert payload["hardware"]["accelerator_used"] is False
    assert payload["workload"]["generations"] == 1
    assert payload["results"]["end_to_end"]["samples"] == [1.0]
    assert payload["units"]["checkpoint_size"] == "bytes"
    assert "--json" in payload["command"]
