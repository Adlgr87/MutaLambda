"""Contract tests for public CI evidence generation."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from scripts import evidence_summary


def _write_junit(path):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", name="pytest")
    for name, outcome in (
        ("passed", None),
        ("failed", "failure"),
        ("error", "error"),
        ("skipped", "skipped"),
    ):
        case = ET.SubElement(suite, "testcase", name=name, time="0.25")
        if outcome:
            ET.SubElement(case, outcome, message=outcome)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def _write_coverage(path):
    if path.suffix == ".json":
        path.write_text(
            json.dumps(
                {
                    "totals": {
                        "percent_covered": 75.0,
                        "covered_lines": 3,
                        "num_statements": 4,
                    }
                }
            ),
            encoding="utf-8",
        )
    else:
        path.write_text(
            '<coverage line-rate="0.75" lines-covered="3" lines-valid="4"/>',
            encoding="utf-8",
        )


def _benchmark_payload():
    return {
        "schema_version": 1,
        "benchmark": "phase6",
        "command": "python bench_phase6.py --reps 1",
        "seed": 42,
        "repetitions": 1,
        "hardware": {"device": "cpu", "cuda_available": False},
        "units": {"end_to_end": "seconds"},
        "results": {"end_to_end": {"samples": [1.0]}},
    }


def test_junit_counts_nested_suites_and_outcomes(tmp_path):
    path = tmp_path / "pytest.xml"
    _write_junit(path)
    result = evidence_summary.parse_junit(path)
    assert result["total"] == 4
    assert result["passed"] == 1
    assert result["failed"] == 1
    assert result["errors"] == 1
    assert result["skipped"] == 1
    assert result["duration_seconds"] == pytest.approx(1.0)


def test_junit_deduplicates_rerun_attempts_and_reconciles_counters(tmp_path):
    path = tmp_path / "pytest.xml"
    path.write_text(
        '<testsuites><testsuite name="pytest" tests="2" failures="0" '
        'errors="0" skipped="0" time="3.0">'
        '<testcase classname="tests.test_flaky" name="test_retried" time="0.4"/>'
        '<testcase classname="tests.test_flaky" name="test_retried" time="0.5"/>'
        '<testcase classname="tests.test_flaky" name="test_retried" time="0.6"/>'
        '<testcase classname="tests.test_stable" name="test_ok" time="0.2"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    result = evidence_summary.parse_junit(path)
    assert result["total"] == 2
    assert result["passed"] == 2
    assert result["rerun_attempts"] == 2
    assert result["duration_seconds"] == pytest.approx(3.0)


def test_junit_rejects_logical_counter_mismatch(tmp_path):
    path = tmp_path / "pytest.xml"
    path.write_text(
        '<testsuites><testsuite name="pytest" tests="3" failures="0" '
        'errors="0" skipped="0">'
        '<testcase classname="tests.test_stable" name="test_ok"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="total counter mismatch"):
        evidence_summary.parse_junit(path)


def test_coverage_json_and_xml_agree(tmp_path):
    json_path = tmp_path / "coverage.json"
    xml_path = tmp_path / "coverage.xml"
    _write_coverage(json_path)
    _write_coverage(xml_path)
    reports = evidence_summary.parse_coverage([json_path, xml_path])
    assert [report["percent"] for report in reports] == [75.0, 75.0]
    assert all(report["covered_lines"] == 3 for report in reports)
    assert all(report["statements"] == 4 for report in reports)


def test_benchmark_schema_rejects_missing_fields_and_gpu_claims(tmp_path):
    path = tmp_path / "benchmark.json"
    payload = _benchmark_payload()
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert evidence_summary.parse_benchmark(path)["payload"]["seed"] == 42

    payload["hardware"]["device"] = "cuda:0"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="device='cpu'"):
        evidence_summary.parse_benchmark(path)

    payload["hardware"]["device"] = "cpu"
    del payload["seed"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="missing benchmark fields: seed"):
        evidence_summary.parse_benchmark(path)


def test_summary_main_preserves_failures_and_writes_json(tmp_path):
    junit = tmp_path / "pytest.xml"
    coverage_json = tmp_path / "coverage.json"
    coverage_xml = tmp_path / "coverage.xml"
    benchmark = tmp_path / "benchmark.json"
    output = tmp_path / "evidence" / "summary.json"
    _write_junit(junit)
    _write_coverage(coverage_json)
    _write_coverage(coverage_xml)
    benchmark.write_text(json.dumps(_benchmark_payload()), encoding="utf-8")

    exit_code = evidence_summary.main(
        [
            "--junit",
            str(junit),
            "--coverage-json",
            str(coverage_json),
            "--coverage-xml",
            str(coverage_xml),
            "--benchmark",
            str(benchmark),
            "--output",
            str(output),
            "--fail-on-failures",
        ]
    )
    assert exit_code == 1
    summary = json.loads(output.read_text(encoding="utf-8"))
    assert summary["tests"]["totals"]["failed"] == 1
    assert summary["tests"]["totals"]["errors"] == 1
    assert len(summary["coverage"]) == 2
    assert len(summary["benchmarks"]) == 1


def test_aggregate_summaries_sums_matrix_reports(tmp_path):
    for python in ("3.10", "3.11"):
        run_dir = tmp_path / f"py{python}"
        run_dir.mkdir()
        junit = run_dir / "pytest.xml"
        _write_junit(junit)
        summary = evidence_summary.build_summary(f"py{python}", [junit], [], [])
        (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    aggregate = evidence_summary.aggregate_summaries(tmp_path)
    assert aggregate["tests"]["totals"]["total"] == 8
    assert aggregate["tests"]["totals"]["passed"] == 2
    assert aggregate["tests"]["totals"]["failed"] == 2
    assert len(aggregate["tests"]["runs"]) == 2


def test_aggregate_summaries_rejects_missing_matrix_leg(tmp_path):
    for python in ("3.10", "3.11"):
        run_dir = tmp_path / f"py{python}"
        run_dir.mkdir()
        junit = run_dir / "pytest.xml"
        _write_junit(junit)
        summary = evidence_summary.build_summary(f"py{python}", [junit], [], [])
        (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    with pytest.raises(ValueError, match="matrix labels mismatch"):
        evidence_summary.aggregate_summaries(
            tmp_path, expected_labels=["py3.10", "py3.11", "py3.12"]
        )


def test_allow_missing_records_partial_evidence(tmp_path):
    junit = tmp_path / "pytest.xml"
    missing_e2e = tmp_path / "e2e.xml"
    output = tmp_path / "summary.json"
    _write_junit(junit)

    exit_code = evidence_summary.main(
        [
            "--junit",
            str(junit),
            "--junit",
            str(missing_e2e),
            "--allow-missing",
            "--output",
            str(output),
        ]
    )
    assert exit_code == 0
    summary = json.loads(output.read_text(encoding="utf-8"))
    assert summary["tests"]["totals"]["total"] == 4
    assert summary["missing"] == [str(missing_e2e)]


def test_fail_on_missing_rejects_partial_evidence(tmp_path):
    junit = tmp_path / "pytest.xml"
    missing = tmp_path / "missing.xml"
    output = tmp_path / "summary.json"
    _write_junit(junit)

    exit_code = evidence_summary.main(
        [
            "--junit",
            str(junit),
            "--junit",
            str(missing),
            "--allow-missing",
            "--fail-on-missing",
            "--output",
            str(output),
        ]
    )
    assert exit_code == 1
    assert output.is_file()
