"""Reproducible CPU benchmark for the AST parse cache and msgpack checkpoints.

Examples:
    python bench_phase6.py
    python bench_phase6.py --generations 3 --population 4 --reps 1 \
        --parse-iters 1000 --json artifacts/benchmark/phase6.json

The benchmark never uses a GPU. ``PHASE6_OUT`` remains supported as a fallback
for callers that predate ``--json``.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import io
import json
import os
import platform
import random
import shlex
import statistics
import sys
import time
import zlib
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from muta_lambda import EvolveConfig, MutaLambdaAgent

# Pre-existing bug (independent of Phase 6): muta_lambda.py uses the global
# name ``_filter_mutant`` but never imports it from mutation_filters. This
# only triggers when num_islands > 1 (differentiated seeding). We inject the
# symbol at runtime so the end-to-end benchmark can run with multi-island
# populations, isolating ONLY the Phase 6 changes.
import muta_lambda as _ml
from mutalambda_core.mutation_filters import _filter_mutant

if not hasattr(_ml, "_filter_mutant"):
    _ml._filter_mutant = _filter_mutant

from mutalambda_config.checkpoint_manager import CheckpointData
from rng_session import RNGSession

try:
    from mutalambda_config.checkpoint_manager import MSGPACK_THRESHOLD
except ImportError:
    MSGPACK_THRESHOLD = None


SEED = (
    "import numpy as np\n"
    "def compute_stats(data):\n"
    "    n = len(data)\n"
    "    mean = 0.0\n"
    "    for i in range(n):\n"
    "        mean += data[i]\n"
    "    mean /= n\n"
    "    variance = 0.0\n"
    "    for i in range(n):\n"
    "        diff = data[i] - mean\n"
    "        variance += diff * diff\n"
    "    variance /= n\n"
    "    std = variance ** 0.5\n"
    "    return mean, std\n"
)


def mock_llm_fn(prompt: str, transcript: list[str] | None = None) -> str:
    """Fast in-process 'LLM' that applies an AST mutation; avoids network/ollama."""
    from mutalambda_core.evolution_engine import ASTMutator

    lines = prompt.split("\n")
    code_lines = [
        line
        for line in lines
        if line.strip()
        and not line.startswith(
            (
                "You are",
                "Task:",
                "Improve",
                "Return",
                "Instructions:",
                "Constraints:",
                "Evaluation",
                "Scoring",
            )
        )
    ]
    code = "\n".join(code_lines).strip()
    if not code:
        mutated = "def solution():\n    return 42\n"
    else:
        mutated = ASTMutator.apply_random_mutation(code)
    if transcript is not None:
        transcript.append(mutated)
    return mutated


def make_config(gens: int = 5, islands: int = 2, pop: int = 4, seed: int = 42) -> EvolveConfig:
    return EvolveConfig(
        num_islands=islands,
        generations=gens,
        population_size=pop,
        master_seed=seed,
        seed_codes=[SEED],
        topology="ring",
        top_k=min(3, pop),
        checkpoint_enabled=False,
        prompt_evolution=False,
        hfc_enabled=False,
        thc_enabled=False,
        spatial_enabled=False,
        workflow_enabled=True,
        allow_untested=True,
        llm_backend="direct",
    )


def run_evolution_once(
    gens: int = 5,
    islands: int = 2,
    pop: int = 4,
    seed: int = 42,
    transcript: list[str] | None = None,
) -> float:
    """Run a real generation loop, silencing stdout. Returns elapsed seconds."""
    from mutalambda_core.evolution_engine import ASTMutator

    random.seed(seed)
    np.random.seed(seed % (2**32 - 1))
    ASTMutator._rng = RNGSession(master_seed=seed).stream("evolution_engine")
    cfg = make_config(gens=gens, islands=islands, pop=pop, seed=seed)
    start = time.perf_counter()
    sink = io.StringIO()

    def llm_fn(prompt: str) -> str:
        return mock_llm_fn(prompt, transcript)

    with redirect_stdout(sink):
        agent = MutaLambdaAgent(
            config=cfg,
            llm_fn=llm_fn,
            test_cases=[{"test": "compute_stats(np.array([1,2,3,4,5]))", "pass": True}],
            task="Optimize compute_stats for speed",
        )
        try:
            agent.run(task="Optimize compute_stats for speed")
        finally:
            agent.shutdown()
    return time.perf_counter() - start


def _stats(samples: Sequence[float]) -> dict[str, Any]:
    return {
        "samples": list(samples),
        "min": min(samples),
        "mean": statistics.mean(samples),
        "stderr": statistics.stdev(samples) / (len(samples) ** 0.5) if len(samples) > 1 else 0.0,
    }


def bench_end_to_end(
    reps: int = 3,
    generations: int = 5,
    population: int = 4,
    islands: int = 2,
    seed: int = 42,
    transcript_sink: list[list[str]] | None = None,
) -> tuple[list[float], float, float]:
    """Run a small evolution repeatedly; retain the historical return shape."""
    samples = []
    collected = [] if transcript_sink is None else transcript_sink
    for _ in range(reps):
        transcript: list[str] = []
        samples.append(
            run_evolution_once(
                gens=generations,
                islands=islands,
                pop=population,
                seed=seed,
                transcript=transcript,
            )
        )
        collected.append(transcript)
    return samples, statistics.mean(samples), min(samples)


def _mutation_transcript_sha256(transcripts: Sequence[Sequence[str]]) -> str:
    """Hash the exact mutation transcript independently of timings and metadata."""
    encoded = json.dumps(transcripts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def bench_parse_cache(code: str, iters: int = 20000, reps: int = 3) -> dict[str, Any]:
    """Compare raw ``ast.parse`` with cold and warm cached parses."""
    import code_hash

    raw_samples = []
    for _ in range(reps):
        started = time.perf_counter()
        for _ in range(iters):
            ast.parse(code)
        raw_samples.append((time.perf_counter() - started) / iters)

    result: dict[str, Any] = {
        "raw_ast_parse": {
            "samples_seconds_per_op": raw_samples,
            "min_seconds_per_op": min(raw_samples),
        },
        "cached_cold": None,
        "cached_warm": None,
        "has_cache": hasattr(code_hash, "cached_parse"),
    }
    if not result["has_cache"]:
        return result

    cached_parse = code_hash.cached_parse
    clear_ast_cache = code_hash.clear_ast_cache
    for _ in range(100):
        cached_parse(code)

    cold_samples = []
    for _ in range(reps):
        clear_ast_cache()
        started = time.perf_counter()
        for _ in range(iters):
            cached_parse(code)
        cold_samples.append((time.perf_counter() - started) / iters)

    clear_ast_cache()
    for _ in range(iters):
        cached_parse(code)
    warm_samples = []
    for _ in range(reps):
        started = time.perf_counter()
        for _ in range(iters):
            cached_parse(code)
        warm_samples.append((time.perf_counter() - started) / iters)

    result["cached_cold"] = {
        "samples_seconds_per_op": cold_samples,
        "min_seconds_per_op": min(cold_samples),
    }
    result["cached_warm"] = {
        "samples_seconds_per_op": warm_samples,
        "min_seconds_per_op": min(warm_samples),
    }
    return result


def make_checkpoint_data(n_islands: int = 6, pop_per: int = 80) -> tuple[CheckpointData, int]:
    """Build a deterministic checkpoint population."""
    populations = []
    for island in range(n_islands):
        population = []
        for index in range(pop_per):
            population.append(
                {
                    "id": f"ind-{island}-{index}",
                    "code": SEED,
                    "score": 0.5 + (index % 100) / 200.0,
                    "generation": index,
                    "fitness": {"primary": 0.5, "novelty": 0.1, "entropy": 0.0},
                }
            )
        populations.append(population)
    total = sum(len(population) for population in populations)
    checkpoint = CheckpointData(
        generation=100,
        best_score=0.95,
        best_code=SEED,
        island_populations=populations,
        island_generations=[100] * n_islands,
        run_id="bench-run",
        task="benchmark",
        random_state=None,
        numpy_state=None,
    )
    return checkpoint, total


def bench_checkpoint_serialization(reps: int = 3) -> dict[str, Any]:
    """Measure JSON and compressed msgpack serialization with raw samples."""
    from mutalambda_config.checkpoint_manager import _serialise_checkpoint

    checkpoint, total = make_checkpoint_data(n_islands=6, pop_per=80)
    serialised = _serialise_checkpoint(checkpoint)

    json_times = []
    json_sizes = []
    for _ in range(reps):
        buffer = io.StringIO()
        started = time.perf_counter()
        json.dump(serialised, buffer, indent=2)
        json_times.append(time.perf_counter() - started)
        json_sizes.append(len(buffer.getvalue().encode("utf-8")))

    result: dict[str, Any] = {
        "total_individuals": total,
        "MSGPACK_THRESHOLD": MSGPACK_THRESHOLD,
        "json": {
            "samples_seconds": json_times,
            "mean_seconds": statistics.mean(json_times),
            "sizes_bytes": json_sizes,
            "mean_bytes": statistics.mean(json_sizes),
        },
        "msgpack": None,
    }

    if importlib.util.find_spec("msgpack") is not None:
        import msgpack

        msgpack_times = []
        msgpack_sizes = []
        for _ in range(reps):
            started = time.perf_counter()
            packed = msgpack.packb(
                serialised,
                use_bin_type=True,
                default=lambda value: value.tolist() if hasattr(value, "tolist") else value,
            )
            compressed = zlib.compress(packed, level=6)
            msgpack_times.append(time.perf_counter() - started)
            msgpack_sizes.append(len(compressed))
        result["msgpack"] = {
            "samples_seconds": msgpack_times,
            "mean_seconds": statistics.mean(msgpack_times),
            "sizes_bytes": msgpack_sizes,
            "mean_bytes": statistics.mean(msgpack_sizes),
        }
    return result


def _hardware_info() -> dict[str, Any]:
    torch_installed = importlib.util.find_spec("torch") is not None
    cuda_available = False
    if torch_installed:
        import torch

        cuda_available = bool(torch.cuda.is_available())
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "device": "cpu",
        "accelerator_used": False,
        "torch_installed": torch_installed,
        "cuda_available": cuda_available,
    }


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generations", "--num-generations", type=_positive_int, default=5)
    parser.add_argument("--population", "--population-size", type=_positive_int, default=4)
    parser.add_argument("--islands", type=_positive_int, default=2)
    parser.add_argument("--reps", type=_positive_int, default=3)
    parser.add_argument("--parse-iters", type=_positive_int, default=20000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--state", default=os.environ.get("PHASE6_STATE", "after"))
    parser.add_argument("--json", type=Path, default=None, help="write machine-readable evidence")
    parser.add_argument(
        "--cpu-only",
        action="store_true",
        help="compatibility flag; this benchmark always runs on CPU",
    )
    return parser


def _validate_args(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    for name in ("generations", "population", "islands", "reps", "parse_iters"):
        if getattr(args, name) < 1:
            parser.error(f"--{name.replace('_', '-')} must be >= 1")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _validate_args(args, parser)
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    output = args.json or Path(os.environ.get("PHASE6_OUT", "artifacts/benchmark/phase6.json"))
    output.parent.mkdir(parents=True, exist_ok=True)
    command = shlex.join([sys.executable, str(Path(__file__).resolve()), *raw_argv])
    started = time.perf_counter()

    print(f"\n=== Phase 6 Benchmark — STATE={args.state} ===")
    print(f"Python {platform.python_version()}  device=cpu  seed={args.seed}")
    print(f"Command: {command}")

    print("\n--- 1. End-to-end evolution ---")
    mutation_transcripts: list[list[str]] = []
    samples, average, minimum = bench_end_to_end(
        reps=args.reps,
        generations=args.generations,
        population=args.population,
        islands=args.islands,
        seed=args.seed,
        transcript_sink=mutation_transcripts,
    )
    transcript_hash = _mutation_transcript_sha256(mutation_transcripts)
    end_to_end = _stats(samples)
    print(f"  samples(s): {[round(sample, 3) for sample in samples]}")
    print(f"  min={minimum:.3f}s  avg={average:.3f}s  stderr={end_to_end['stderr']:.3f}s")
    print(f"  mutation_transcript_sha256={transcript_hash}")

    print("\n--- 2. Parse cache isolation ---")
    parse_results = bench_parse_cache(SEED, iters=args.parse_iters, reps=args.reps)
    raw_us = parse_results["raw_ast_parse"]["min_seconds_per_op"] * 1e6
    print(f"  raw_ast_parse: min={raw_us:.2f} us/op")
    if parse_results["cached_warm"] is not None:
        warm_us = parse_results["cached_warm"]["min_seconds_per_op"] * 1e6
        print(f"  cached_parse(warm): min={warm_us:.4f} us/op  speedup={raw_us / warm_us:.0f}x")

    print("\n--- 3. Checkpoint serialization ---")
    checkpoint = bench_checkpoint_serialization(reps=args.reps)
    print(f"  population: {checkpoint['total_individuals']} individuals")
    print(
        f"  JSON: avg_size={checkpoint['json']['mean_bytes'] / 1024:.1f} KB  "
        f"avg_time={checkpoint['json']['mean_seconds'] * 1000:.3f} ms"
    )
    if checkpoint["msgpack"] is not None:
        print(
            f"  Msgpack: avg_size={checkpoint['msgpack']['mean_bytes'] / 1024:.1f} KB  "
            f"avg_time={checkpoint['msgpack']['mean_seconds'] * 1000:.3f} ms"
        )

    payload = {
        "schema_version": 1,
        "benchmark": "phase6",
        "state": args.state,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "command": command,
        "seed": args.seed,
        "repetitions": args.reps,
        "parse_iterations": args.parse_iters,
        "workload": {
            "generations": args.generations,
            "population": args.population,
            "islands": args.islands,
            "checkpoint_individuals": checkpoint["total_individuals"],
            "mutation_transcript_sha256": transcript_hash,
        },
        "hardware": _hardware_info(),
        "units": {
            "end_to_end": "seconds",
            "parse_cache": "seconds_per_operation",
            "checkpoint_time": "seconds",
            "checkpoint_size": "bytes",
        },
        "results": {
            "end_to_end": end_to_end,
            "parse_cache": parse_results,
            "checkpoint": checkpoint,
        },
        "duration_seconds": time.perf_counter() - started,
    }
    output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"\n  [state={args.state}] done in {payload['duration_seconds']:.3f}s")
    print(f"  results -> {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
