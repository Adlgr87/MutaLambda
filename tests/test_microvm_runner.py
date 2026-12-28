"""Tests for the MicroVMRunner (bwrap-based namespace isolation).

These tests verify:
1. Functional correctness via the factory ``create_runner(mode="microvm")``.
2. Security scanning is enforced before execution.
3. bwrap availability is detected and reported gracefully.
"""

from __future__ import annotations

import os
import shutil
import socket
import sys

import pytest

from runners import MicroVMRunner, EvalResult, create_runner, scan_code_security


@pytest.fixture
def microvm_factory():
    return lambda **kw: create_runner(mode="microvm", timeout_sec=5.0, **kw)


@pytest.fixture
def simple_tests():
    return [{"function": "add", "args": [2, 3], "expected": 5}]


# ── Functional correctness ────────────────────────────────────────────────────


def test_microvm_runner_basic_pass(simple_tests):
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    code = "def add(a, b):\n    return a + b\n"
    result = MicroVMRunner(timeout_sec=5.0, enforce_ast_scan=False).run(code, simple_tests)
    assert result.passed == 1
    assert result.metrics.get("correctness") == 1.0


def test_microvm_runner_factory(microvm_factory, simple_tests):
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    runner = microvm_factory(enforce_ast_scan=False)
    code = "def add(a, b):\n    return a + b\n"
    result = runner.run(code, simple_tests)
    assert isinstance(result, EvalResult)
    assert result.passed == 1


def test_microvm_runner_quick_task():
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    runner = MicroVMRunner(timeout_sec=5.0, enforce_ast_scan=False)
    code = "def quick():\n    return 42\n"
    tests = [{"function": "quick", "args": [], "expected": 42}]
    result = runner.run(code, tests)
    assert result.passed == 1


def test_microvm_runner_imports_encodings_runtime():
    """Python 3.10 must import the stdlib encodings package inside bwrap."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    code = (
        "import encodings.aliases\n"
        "def probe():\n"
        "    return encodings.aliases.aliases.get('utf8') == 'utf_8'\n"
    )
    tests = [{"function": "probe", "args": [], "expected": True}]
    runner = MicroVMRunner(timeout_sec=5.0, enforce_ast_scan=False)
    result = runner.run(code, tests)
    assert result.passed is True
    assert result.metrics.get("correctness") == 1.0


# ── Security scanning ─────────────────────────────────────────────────────────


def test_microvm_runner_blocks_import_os(simple_tests):
    """AST scan must block dangerous code before execution."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed (MicroVMRunner now fails closed without it)")
    runner = MicroVMRunner(enforce_ast_scan=True, timeout_sec=5.0)
    code = "import os\n" + "def add(a, b):\n    return a + b\n"
    result = runner.run(code, simple_tests)
    assert "security_scan" in result.stderr or "security" in (result.stderr or "").lower()


def test_microvm_runner_blocks_exec(simple_tests):
    """AST scan must block exec() calls."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed (MicroVMRunner now fails closed without it)")
    runner = MicroVMRunner(enforce_ast_scan=True, timeout_sec=5.0)
    code = 'def add(a, b):\n    exec("import os")\n    return a + b\n'
    result = runner.run(code, simple_tests)
    assert "security_scan" in result.stderr or "security" in (result.stderr or "").lower()


def test_microvm_runner_ast_scan_disabled_allows(simple_tests):
    """With enforce_ast_scan=False, safe code should execute via bwrap."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    runner = MicroVMRunner(enforce_ast_scan=False, timeout_sec=5.0)
    code = "def add(a, b):\n    return a + b\n"
    result = runner.run(code, simple_tests)
    assert result.passed == 1


# ── bwrap availability ────────────────────────────────────────────────────────


def test_microvm_runner_fails_closed_when_bwrap_missing(monkeypatch):
    """ML-002 / ADR-0038: missing bwrap must raise (fail closed), not warn."""
    import runners

    monkeypatch.setattr(runners.shutil, "which", lambda _name: None)

    # Hardened default (enforce_ast_scan=True) refuses to be constructed.
    with pytest.raises(RuntimeError):
        MicroVMRunner(enforce_ast_scan=True, timeout_sec=5.0)

    # Dev opt-out (enforce_ast_scan=False) still constructs and surfaces a
    # graceful per-candidate error instead of executing without isolation.
    runner = MicroVMRunner(enforce_ast_scan=False, timeout_sec=5.0)
    code = "def f(): pass\n"
    tests = [{"function": "f", "args": [], "expected": None}]
    result = runner.run(code, tests)
    assert not result.passed
    assert "bwrap" in (result.stderr or "").lower()


def test_microvm_runner_bwrap_missing():
    """When bwrap is missing, runner should return graceful error."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed (fail-closed behavior covered above)")
    runner = MicroVMRunner(enforce_ast_scan=False, timeout_sec=5.0)
    # We simulate by patching the bwrap command to a non-existent path.
    import runners

    original_build = runner._build_sandbox

    def fake_build(python_bin):
        cmd = original_build(python_bin)
        cmd[0] = "/nonexistent/bwrap"  # Simulate bwrap missing
        return cmd

    runner._build_sandbox = fake_build
    code = "def f(): pass\n"
    tests = [{"function": "f", "args": [], "expected": None}]
    result = runner.run(code, tests)
    # Should hit FileNotFoundError for bwrap
    assert "bwrap" in result.stderr.lower() or result.stdout == ""


# ── Integration with existing patterns ────────────────────────────────────────


def test_microvm_runner_passes_expressions(simple_tests):
    """MicroVMRunner should handle expression-based tests like SubprocessRunner."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    runner = MicroVMRunner(enforce_ast_scan=False, timeout_sec=5.0)
    code = "def multiply(x, y):\n    return x * y\n"
    tests = [{"function": "multiply", "args": [3, 7], "expected": 21}]
    result = runner.run(code, tests)
    assert result.passed == 1
    assert result.metrics.get("correctness") == 1.0


def test_microvm_runner_multiple_test_cases():
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    runner = MicroVMRunner(enforce_ast_scan=False, timeout_sec=5.0)
    code = "def factorial(n):\n    return 1 if n < 2 else n * factorial(n-1)\n"
    tests = [
        {"function": "factorial", "args": [0], "expected": 1},
        {"function": "factorial", "args": [1], "expected": 1},
        {"function": "factorial", "args": [5], "expected": 120},
    ]
    result = runner.run(code, tests)
    assert result.metrics["tests_passed"] == 3.0
    assert result.metrics["correctness"] == 1.0


# ── EvaluationService integration observability ──────────────────────


def test_evaluation_service_last_mode_microvm_serial():
    """EvaluationService.last_mode reflects the active runner/serial mode."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed (microvm runner now fails closed without it)")
    from mutalambda_core.evaluation_service import EvaluationService

    svc = EvaluationService(
        test_cases=[{"function": "add", "args": [1, 1], "expected": 2}],
        runner_mode="microvm",
        timeout_sec=3.0,
        max_workers=1,
    )
    # Trigger evaluate_batch (single code forces serial microvm path).
    svc.evaluate_batch(["def add(a,b): return a+b"])
    assert svc.last_mode is not None
    assert "microvm" in svc.last_mode, f"expected microvm in mode, got {svc.last_mode!r}"


def test_evaluation_service_last_mode_cache_only():
    """when all results are cached, last_mode='cache-only'."""
    from mutalambda_core.evaluation_service import EvaluationService

    svc = EvaluationService(
        test_cases=[{"function": "add", "args": [1, 1], "expected": 2}],
        runner_mode="subprocess",
        timeout_sec=3.0,
        max_workers=4,
        cache_enabled=True,
    )
    code = "def add(a,b): return a+b"
    svc.evaluate_batch([code])  # populate cache
    svc.evaluate_batch([code])  # second pass: all cached
    assert svc.last_mode == "cache-only"


def test_evaluation_service_last_mode_pool_parallel():
    """subprocess mode with multiple workers sets parallel mode tag."""
    from mutalambda_core.evaluation_service import EvaluationService

    svc = EvaluationService(
        test_cases=[{"function": "add", "args": [1, 1], "expected": 2}],
        runner_mode="subprocess",
        timeout_sec=3.0,
        max_workers=2,
        cache_enabled=False,
    )
    svc.evaluate_batch(["def add(a,b): return a+b"])
    assert svc.last_mode and svc.last_mode.startswith("pool-parallel")


# ── Cross-language transfer blocking hardening ──────────────────────


def _safe_candidate(code, tests):
    """Run candidate in a hardened microvm sandbox."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    runner = MicroVMRunner(enforce_ast_scan=False, timeout_sec=8.0, memory_mb=256)
    return runner.run(code, tests)


def test_microvm_blocks_host_filesystem_write(tmp_path):
    """The hardened sandbox must not expose a writable host directory."""
    host_marker = tmp_path / "host_probe_marker"
    code = (
        "import os\n"
        "def probe():\n"
        "    try:\n"
        f"        with open({str(host_marker)!r}, 'w') as f:\n"
        "            f.write('x')\n"
        "        return 1\n"
        "    except Exception:\n"
        "        return 0\n"
    )
    tests = [{"function": "probe", "args": [], "expected": 0}]
    # enforce_ast_scan=True would block import os; disable to test the sandbox
    # boundary itself (the real boundary must hold even if AST is bypassed).
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    runner = MicroVMRunner(enforce_ast_scan=False, timeout_sec=8.0, memory_mb=256)
    result = runner.run(code, tests)
    assert not host_marker.exists(), "candidate wrote to the host filesystem"
    assert result.passed, f"candidate did not execute the filesystem probe: {result.stdout!r}"


def test_microvm_blocks_network_egress():
    """Network egress is blocked: --unshare-net removes all interfaces."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    code = (
        "import socket\n"
        "import sys\n"
        "def probe():\n"
        "    s = socket.socket()\n"
        "    s.settimeout(1.0)\n"
        "    try:\n"
        f"        s.connect(('127.0.0.1', {port}))\n"
        "        sys.stderr.write('CONNECTED\\n')\n"
        "        return 1\n"
        "    except Exception:\n"
        "        sys.stderr.write('BLOCKED\\n')\n"
        "        return 0\n"
        "    finally:\n"
        "        s.close()\n"
    )
    tests = [{"function": "probe", "args": [], "expected": 0}]
    runner = MicroVMRunner(enforce_ast_scan=False, timeout_sec=8.0, memory_mb=256)
    try:
        result = runner.run(code, tests)
    finally:
        listener.close()
    # Connection must fail (no loopback because net ns is unshared & empty).
    assert result.passed is True, (
        "candidate did not report the expected blocked connection; "
        f"stdout={result.stdout!r}; stderr={result.stderr!r}"
    )
    assert result.metrics.get("correctness") == 1.0
    assert "BLOCKED" in (result.stderr or "")


def test_microvm_build_sandbox_binds_python_prefixes():
    """uv/setup-python symlinks need both the venv and base interpreter mounted."""
    runner = MicroVMRunner(timeout_sec=5.0)
    cmd = runner._build_sandbox(sys.executable, "/tmp/_work_dummy")
    for path in (sys.prefix, sys.base_prefix):
        assert os.path.realpath(path) in cmd, f"missing read-only Python path: {path}"
    resolved = os.path.realpath(sys.executable)
    assert resolved in cmd or os.path.dirname(resolved) in cmd


def test_microvm_build_sandbox_has_no_writable_host_bind():
    """Static guarantee: the hardened sandbox binds no host dir read-write."""
    if not shutil.which("bwrap"):
        pytest.skip("bwrap not installed")
    runner = MicroVMRunner(timeout_sec=5.0)
    cmd = runner._build_sandbox(sys.executable, "/tmp/_work_dummy")
    # No '--bind' (writable) entries for host paths; only ro-binds allowed.
    for i, tok in enumerate(cmd):
        assert (
            tok != "--bind" or cmd[i + 1] == "/tmp"
        ), f"unexpected writable host bind in sandbox: {cmd}"
