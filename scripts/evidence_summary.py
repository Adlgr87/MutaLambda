#!/usr/bin/env python3
"""Validate and summarise CI evidence without hiding failed test results."""

from __future__ import annotations

import argparse
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


def parse_junit(path: Path) -> dict[str, Any]:
    """Count logical tests, deduplicating pytest-rerunfailures attempts."""
    root = ET.parse(path).getroot()
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError(f"{path}: expected testsuite/testsuites, got {root.tag!r}")
    cases = root.findall(".//testcase")
    attempts_by_test: dict[tuple[str, str], list[ET.Element]] = {}
    for case in cases:
        key = (case.attrib.get("classname", ""), case.attrib.get("name", ""))
        attempts_by_test.setdefault(key, []).append(case)

    counts: dict[str, Any] = {
        "total": len(attempts_by_test),
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
    }
    for attempts in attempts_by_test.values():
        if any(case.find("failure") is not None for case in attempts):
            counts["failed"] += 1
        elif any(case.find("error") is not None for case in attempts):
            counts["errors"] += 1
        elif any(case.find("skipped") is not None for case in attempts):
            counts["skipped"] += 1
        else:
            counts["passed"] += 1

    suites = [root] if root.tag == "testsuite" else root.findall(".//testsuite")
    if suites and all("tests" in suite.attrib for suite in suites):
        declared = {
            "total": sum(int(suite.attrib["tests"]) for suite in suites),
            "failed": sum(int(suite.attrib.get("failures", 0)) for suite in suites),
            "errors": sum(int(suite.attrib.get("errors", 0)) for suite in suites),
            "skipped": sum(int(suite.attrib.get("skipped", 0)) for suite in suites),
        }
        for counter, value in declared.items():
            if counts[counter] != value:
                raise ValueError(
                    f"{path}: JUnit {counter} counter mismatch: "
                    f"declared {value}, logical testcases {counts[counter]}"
                )

    if suites and any("time" in suite.attrib for suite in suites):
        duration = sum(float(suite.attrib.get("time", 0.0)) for suite in suites)
    else:
        duration = sum(float(case.attrib.get("time", 0.0) or 0.0) for case in cases)
    counts["duration_seconds"] = duration
    counts["rerun_attempts"] = len(cases) - len(attempts_by_test)
    counts["path"] = str(path)
    return counts


def _coverage_values(path: Path) -> tuple[float, int, int]:
    if path.suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        totals = payload["totals"]
        percent = float(totals["percent_covered"])
        statements = int(totals["num_statements"])
        covered = int(totals["covered_lines"])
    elif path.suffix == ".xml":
        root = ET.parse(path).getroot()
        if root.tag != "coverage":
            raise ValueError(f"{path}: expected coverage root")
        percent = float(root.attrib["line-rate"]) * 100.0
        statements = int(root.attrib["lines-valid"])
        covered = int(root.attrib["lines-covered"])
    else:
        raise ValueError(f"{path}: coverage file must be .xml or .json")
    if not 0.0 <= percent <= 100.0:
        raise ValueError(f"{path}: invalid coverage percentage {percent}")
    if statements < covered or covered < 0:
        raise ValueError(f"{path}: inconsistent coverage counts")
    return percent, covered, statements


def parse_coverage(paths: list[Path]) -> list[dict[str, Any]]:
    reports: list[dict[str, Any]] = []
    for path in paths:
        percent, covered, statements = _coverage_values(path)
        reports.append(
            {
                "path": str(path),
                "percent": percent,
                "covered_lines": covered,
                "statements": statements,
            }
        )
    return reports


def parse_benchmark(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    required = {
        "schema_version",
        "benchmark",
        "command",
        "seed",
        "repetitions",
        "hardware",
        "units",
        "results",
    }
    missing = sorted(required - payload.keys())
    if missing:
        raise ValueError(f"{path}: missing benchmark fields: {', '.join(missing)}")
    if payload["hardware"].get("device") != "cpu":
        raise ValueError(f"{path}: this CPU evidence workflow requires device='cpu'")
    return {"path": str(path), "payload": payload}


def _existing_paths(paths: list[Path], allow_missing: bool) -> tuple[list[Path], list[str]]:
    present = [path for path in paths if path.is_file()]
    missing = [str(path) for path in paths if not path.is_file()]
    if missing and not allow_missing:
        raise FileNotFoundError(f"missing evidence files: {', '.join(missing)}")
    return present, missing


def build_summary(
    label: str,
    junit: list[Path],
    coverage: list[Path],
    benchmarks: list[Path],
    *,
    allow_missing: bool = False,
) -> dict[str, Any]:
    junit_paths, missing_junit = _existing_paths(junit, allow_missing)
    coverage_paths, missing_coverage = _existing_paths(coverage, allow_missing)
    benchmark_paths, missing_benchmarks = _existing_paths(benchmarks, allow_missing)
    suites = [parse_junit(path) for path in junit_paths]
    totals: dict[str, Any] = {
        key: sum(int(suite[key]) for suite in suites)
        for key in ("total", "passed", "failed", "errors", "skipped")
    }
    totals["duration_seconds"] = sum(float(suite["duration_seconds"]) for suite in suites)
    return {
        "schema_version": 1,
        "label": label,
        "tests": {"totals": totals, "suites": suites},
        "coverage": parse_coverage(coverage_paths),
        "benchmarks": [parse_benchmark(path) for path in benchmark_paths],
        "missing": missing_junit + missing_coverage + missing_benchmarks,
    }


def aggregate_summaries(
    directory: Path, expected_labels: list[str] | None = None
) -> dict[str, Any]:
    paths = sorted(directory.rglob("summary.json"))
    if not paths:
        raise ValueError(f"{directory}: no summary.json files found")
    summaries = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    if expected_labels is not None:
        actual_labels = sorted(str(item["label"]) for item in summaries)
        expected = sorted(expected_labels)
        if actual_labels != expected:
            raise ValueError(
                f"{directory}: matrix labels mismatch: expected {expected}, got {actual_labels}"
            )
    totals: dict[str, Any] = {
        key: sum(int(item["tests"]["totals"][key]) for item in summaries)
        for key in ("total", "passed", "failed", "errors", "skipped")
    }
    totals["duration_seconds"] = sum(
        float(item["tests"]["totals"]["duration_seconds"]) for item in summaries
    )
    return {
        "schema_version": 1,
        "label": "matrix aggregate",
        "tests": {"totals": totals, "runs": summaries},
        "coverage": [report for item in summaries for report in item["coverage"]],
        "benchmarks": [report for item in summaries for report in item["benchmarks"]],
        "missing": [path for item in summaries for path in item.get("missing", [])],
    }


def _markdown(summary: dict[str, Any]) -> str:
    tests = summary["tests"]
    totals = tests["totals"]
    lines = [
        f"## CI evidence — {summary['label']}",
        "",
        "| Tests | Passed | Failed | Errors | Skipped | Duration (s) |",
        "|---:|---:|---:|---:|---:|---:|",
        (
            f"| {totals['total']} | {totals['passed']} | {totals['failed']} | "
            f"{totals['errors']} | {totals['skipped']} | {totals['duration_seconds']:.3f} |"
        ),
        "",
    ]
    suites = tests.get("suites", [])
    if suites:
        lines.extend(
            [
                "| Suite | Total | Passed | Failed | Errors | Skipped |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        for suite in suites:
            lines.append(
                f"| `{suite['path']}` | {suite['total']} | {suite['passed']} | "
                f"{suite['failed']} | {suite['errors']} | {suite['skipped']} |"
            )
        lines.append("")
    if summary["coverage"]:
        lines.extend(
            [
                "| Coverage report | Line coverage (%) | Covered / statements |",
                "|---|---:|---:|",
            ]
        )
        for report in summary["coverage"]:
            lines.append(
                f"| `{report['path']}` | {report['percent']:.2f} | "
                f"{report['covered_lines']} / {report['statements']} |"
            )
        lines.append("")
    if summary["benchmarks"]:
        lines.extend(
            [
                "| Benchmark | Device | Seed | Repetitions | Command |",
                "|---|---|---:|---:|---|",
            ]
        )
        for report in summary["benchmarks"]:
            payload = report["payload"]
            lines.append(
                f"| `{report['path']}` | {payload['hardware']['device']} | "
                f"{payload['seed']} | {payload['repetitions']} | "
                f"`{payload['command']}` |"
            )
        lines.append("")
    if summary.get("missing"):
        lines.extend(["### Missing evidence", ""])
        lines.extend(f"- `{path}`" for path in summary["missing"])
        lines.append("")
    return "\n".join(lines)


def write_summary(summary: dict[str, Any], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    markdown = _markdown(summary)
    print(markdown)
    github_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if github_summary:
        with Path(github_summary).open("a", encoding="utf-8") as handle:
            handle.write(markdown + "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", default="local")
    parser.add_argument("--junit", action="append", type=Path, default=[])
    parser.add_argument("--coverage-json", action="append", type=Path, default=[])
    parser.add_argument("--coverage-xml", action="append", type=Path, default=[])
    parser.add_argument("--benchmark", action="append", type=Path, default=[])
    parser.add_argument("--aggregate-dir", type=Path)
    parser.add_argument(
        "--expected-label",
        action="append",
        default=[],
        help="require this exact label in an aggregate matrix (repeat once per leg)",
    )
    parser.add_argument("--output", type=Path, default=Path("artifacts/evidence/summary.json"))
    parser.add_argument(
        "--allow-missing",
        action="store_true",
        help="write a partial summary that records missing evidence files",
    )
    parser.add_argument(
        "--fail-on-failures",
        action="store_true",
        help="return non-zero when a JUnit report contains failures or errors",
    )
    parser.add_argument(
        "--fail-on-missing",
        action="store_true",
        help="return non-zero when expected evidence files are missing",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.aggregate_dir:
            summary = aggregate_summaries(
                args.aggregate_dir,
                expected_labels=args.expected_label or None,
            )
        else:
            if not args.junit:
                raise ValueError("at least one --junit report is required")
            summary = build_summary(
                args.label,
                args.junit,
                args.coverage_json + args.coverage_xml,
                args.benchmark,
                allow_missing=args.allow_missing,
            )
        write_summary(summary, args.output)
    except (OSError, ValueError, KeyError, ET.ParseError, json.JSONDecodeError) as exc:
        print(f"evidence summary failed: {exc}")
        return 1
    totals = summary["tests"]["totals"]
    if args.fail_on_failures and (totals["failed"] or totals["errors"]):
        return 1
    if args.fail_on_missing and summary.get("missing"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
