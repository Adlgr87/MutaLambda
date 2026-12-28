"""Island evolution unit.

This module contains the :class:`Island` unit (one population + its local
evolution loop). The multi-island coordinator (``IslandPool``) lives in
``mutalambda_core.island_evolution``.
"""

from __future__ import annotations

import ast
import copy
import heapq
import logging
import random
import time
from typing import Any, Callable, Dict, List, Optional

from mutalambda_core.evolution_engine import (
    ASTMutator,
    CoreEvolutionEngine,
    ast_crossover,
    component_evolve,
)
from mutalambda_core.code_hash import cached_parse
from mutalambda_core.models import EvalResult, Individual, IslandConfig
from sandbox import SandboxEvaluator
from workflow_protocol import (
    PASS,
    RETRYABLE_FAIL,
    ProtocolStage,
    ProtocolTrace,
    ProtocolWorkflow,
    artifact_ref,
    make_stage_result,
    security_findings,
)

try:
    from muta_ext.scientific.validation import run_scientific_validation_stage
except Exception:  # pragma: no cover - graceful degradation
    run_scientific_validation_stage = None


logger = logging.getLogger("MutaLambda")


# Protocol for optional migration_bus components (prevents getattr typos)
from typing import Protocol


class MigrationBusProtocol(Protocol):
    """Protocol for optional migration bus components."""

    def register_island(self, island_id: int, island: Any) -> None: ...
    def migrate(self, island_id: int, migrants: List[Any]) -> None: ...
    def operator_bandit(self) -> Any: ...
    def metrics(self) -> Any: ...


class Island:
    """Unidad de evolución independiente."""

    def __init__(
        self,
        island_id: int,
        config: IslandConfig,
        llm_fn: Callable[[str], str],
        evaluator: SandboxEvaluator,
        migration_bus: Any,
    ):
        self.id = island_id
        self.config = config
        self.llm_fn = llm_fn
        self.evaluator = evaluator
        self.migration_bus = migration_bus
        # Per-island RNG (wired from RNGSession when available; FIX 8)
        # ReproducibilitySection.seed feeds through RNGSession.master_seed,
        # and RNGSession.island(island_id) derives a per-island seed from it.
        # Fall back to unseeded Random() only when no RNGSession is provided.
        rng_session = getattr(config, "rng_session", None)
        if rng_session is not None:
            self.rng = rng_session.island(island_id)
        else:
            self.rng = random.Random()
        self.core_engine = CoreEvolutionEngine()

        self.population: List[Individual] = []
        self.generation: int = 0
        self.local_best: Optional[Individual] = None
        self._history: List[float] = []
        self._protocol_run_id: str = "unbound"
        self._protocol_trace_sink: Optional[Callable[[ProtocolTrace], None]] = None
        self._protocol_agent: Any = None
        self._workflow_enabled: bool = True
        self._workflow_max_retries: int = 1
        self._workflow_correctness_threshold: float = 1.0
        self._workflow_require_score_improvement: bool = False
        self._workflow_enforce_security: bool = True
        # Deferred migration queue (applied at start of next generation).
        self._pending_migrants: List[Individual] = []
        self._baseline_code: str = ""
        self._api_policy: str = "strict"
        self._enforce_api_fingerprint: bool = False
        self._enforce_differential: bool = False
        self._scientific_config = {}

        self.migration_bus.register_island(island_id, self)

    def configure_protocol(
        self,
        *,
        run_id: str,
        trace_sink: Optional[Callable[[ProtocolTrace], None]],
        agent: Any,
        config: Any,
    ) -> None:
        """Attach run-scoped workflow state for traceability and gates."""
        self._protocol_run_id = run_id
        self._protocol_trace_sink = trace_sink
        self._protocol_agent = agent
        self._workflow_enabled = getattr(config, "workflow_enabled", True)
        self._workflow_max_retries = max(0, int(getattr(config, "workflow_max_retries", 1)))
        self._workflow_correctness_threshold = float(
            getattr(config, "workflow_correctness_threshold", 1.0)
        )
        self._workflow_require_score_improvement = bool(
            getattr(config, "workflow_require_score_improvement", False)
        )
        self._workflow_enforce_security = bool(getattr(config, "workflow_enforce_security", True))
        self._api_policy = str(getattr(config, "target_api_policy", "strict") or "strict")
        self._enforce_api_fingerprint = bool(getattr(config, "enforce_api_fingerprint", False))
        self._enforce_differential = bool(getattr(config, "enforce_differential", False))
        self._scientific_config = getattr(config, "scientific_config", {}) or {}
        seeds = getattr(config, "seed_codes", None) or []
        if seeds and not self._baseline_code:
            self._baseline_code = seeds[0]

    def seed_population(self, codes: List[str]) -> None:
        """Inicializa la población con semillas de código."""
        self.population = [Individual(code=c) for c in codes[: self.config.population_size]]
        if codes and not self._baseline_code:
            self._baseline_code = codes[0]

    def step(self) -> None:
        """Un paso completo (compat): evolución local + migración inmediata.

        Preferir el pipeline por fases del IslandPool (barreras de generación)
        que separa evolve / stage / apply para evitar races.
        """
        self.step_local()
        self.migration_bus.migrate(self.id, self.generation - 1)

    def step_local(self) -> None:
        """Fase local: aplicar migrantes pendientes → evolucionar (sin migrar)."""
        self.apply_pending_migrants()
        self._evolve_local()
        self.generation += 1

    def queue_migrant(self, individual: Individual) -> None:
        """Encola un inmigrante para aplicarlo al inicio de la próxima generación."""
        migrant = copy.deepcopy(individual)
        migrant.score = float("-inf")
        migrant.fitness = None
        migrant.passed = False
        self._pending_migrants.append(migrant)

    def apply_pending_migrants(self) -> int:
        """Aplica la cola de migrantes (Fase D). No evalúa mientras se muta la pop."""
        if not self._pending_migrants:
            return 0
        count = 0
        for migrant in self._pending_migrants:
            self.receive_migrant(migrant)
            count += 1
        self._pending_migrants.clear()
        return count

    def _evolve_local(self) -> None:
        """Evaluación → selección elitista → mutación."""
        if not self.population:
            return

        codes = [ind.code for ind in self.population]
        results = self.evaluator.evaluate_batch(codes)
        self._score_population(results)
        self._update_operator_bandit(results)
        self._observe_patterns()
        self.population = self._apply_thc()
        self._record_lineage()
        self._track_local_best()
        self._score_advanced()
        elites, use_nsga2, error_map = self._select_elites(results)
        self.population = self._generate_children(elites, error_map, use_nsga2)

    def _score_population(self, results: List[Any]) -> None:
        for ind, res in zip(self.population, results):
            ind.score = res.score
            ind.fitness = res.fitness
            ind.passed = bool(res.passed and res.fitness.correctness >= 1.0)

    def _observe_patterns(self) -> None:
        pm = getattr(self.migration_bus, "pattern_memory", None)
        if pm is None:
            return
        for ind in self.population:
            if ind.passed:
                pm.observe(
                    "code_shape",
                    self._pattern_signature(ind.code),
                    True,
                    f"island:{self.id}",
                    ind.id,
                )

    def _apply_thc(self) -> List:
        engine = getattr(self.migration_bus, "thc_engine", None)
        if engine is None:
            return self.population
        return engine.apply(self.population, self.evaluator, self.generation)

    def _record_lineage(self) -> None:
        if (
            self.migration_bus is None
            or getattr(self.migration_bus, "lineage_graph", None) is None
            or self.generation <= 0
        ):
            return
        lineage = self.migration_bus.lineage_graph
        pop_by_id = {p.id: p for p in self.population}
        for ind in self.population:
            if not ind.parent_ids:
                continue
            try:
                parents = []
                for pid in ind.parent_ids:
                    if pid in pop_by_id:
                        parents.append(pop_by_id[pid])
                    elif pid in getattr(lineage, "nodes", {}):
                        node = lineage.nodes[pid]
                        parents.append(Individual(id=pid, code=node.code or "", score=node.score))
                    else:
                        parents.append(Individual(id=pid, code=""))
                reason = getattr(ind, "creation_reason", "mutation")
                lineage.record(
                    ind,
                    parents,
                    self.generation,
                    self.id,
                    reason=reason,
                )
            except Exception as exc:
                logger.warning("Failed to record lineage for %s: %s", ind.id, exc)

    def _track_local_best(self) -> None:
        if not self.population:
            return
        top = max(self.population, key=lambda x: x.score)
        self._history.append(top.score)
        if self.local_best is None or top.score > self.local_best.score:
            self.local_best = copy.deepcopy(top)
            logger.info(
                "Island %d — gen %d — nuevo mejor local: score=%.4f",
                self.id,
                self.generation,
                top.score,
            )

    def _score_advanced(self) -> None:
        adv = getattr(self.migration_bus, "advanced_selection", None)
        if adv is not None:
            adv.score_population(self.population)

    def _select_elites(self, results: List[Any]):
        try:
            from mutalambda_engines.nsga2 import nsga2_select, nsga2_tournament_select

            elites = nsga2_select(self.population, self.config.top_k)
            use_nsga2 = True
        except ImportError:
            import heapq

            elites = heapq.nlargest(self.config.top_k, self.population, key=lambda x: x.score)
            use_nsga2 = False
        error_map: Dict[str, str] = {}
        for ind, res in zip(self.population, results):
            if res.stderr and not res.passed:
                error_map[ind.id] = "\n".join(res.stderr.splitlines()[:3])
        return elites, use_nsga2, error_map

    def _generate_children(
        self, elites: List[Individual], error_map: Dict[str, str], use_nsga2: bool
    ) -> List[Individual]:
        new_pop: List[Individual] = list(elites)
        while len(new_pop) < self.config.population_size:
            parent = self._pick_parent(elites, use_nsga2)
            child = self._reproduce(parent, elites, error_map)
            new_pop.append(child)
        return new_pop

    def _pick_parent(self, elites: List[Individual], use_nsga2: bool) -> Individual:
        if use_nsga2 and len(elites) >= 2 and self.rng.random() < 0.7:
            from mutalambda_engines.nsga2 import nsga2_tournament_select

            parents = nsga2_tournament_select(elites, 1, rng=self.rng)
            return parents[0] if parents else self.rng.choice(elites)
        return self.rng.choice(elites)

    def _reproduce(
        self, parent: Individual, elites: List[Individual], error_map: Dict[str, str]
    ) -> Individual:
        child_parents: List[Individual] = [parent]
        strategy = self._select_operator_strategy(parent, elites)
        if strategy == "redesign":
            mutated_code = self._redesign(parent.code, parent.score)
        elif strategy == "crossover":
            mate_candidates = [e for e in elites if e.id != parent.id]
            if mate_candidates:
                other = self.rng.choice(mate_candidates)
                mutated_code = self._crossover(parent.code, other.code)
                child_parents.append(other)
            else:
                strategy = "mutation"
                error_info = error_map.get(parent.id, "")
                mutated_code = self._mutate_with_context(parent.code, parent.score, error_info)
        elif strategy == "ast":
            mutated_code = ASTMutator.apply_random_mutation(parent.code)
        elif strategy == "component":
            mutated_code = component_evolve(parent.code, rng=self.rng)
        else:
            strategy = "llm" if strategy == "llm" else "mutation"
            error_info = error_map.get(parent.id, "")
            mutated_code = self._mutate_with_context(parent.code, parent.score, error_info)
        child = self._build_child_candidate(
            parent=parent,
            child_parents=child_parents,
            mutated_code=mutated_code,
            strategy=strategy,
            candidate_index=len(self.population),
        )
        setattr(child, "operator", strategy)
        if child_parents:
            setattr(child, "parent_score", float(parent.score))
        return child

    def _select_operator_strategy(self, parent: Individual, elites: List[Individual]) -> str:
        """Choose redesign/crossover/mutation/ast via bandit or legacy heuristic."""
        bandit = getattr(self.migration_bus, "operator_bandit", None)
        if bandit is not None:
            try:
                op = bandit.select()
                # Map bandit arms to island strategies.
                if op == "redesign":
                    return "redesign"
                if op == "crossover" and len(elites) >= 2:
                    return "crossover"
                if op == "ast":
                    return "ast"
                if op == "component":
                    return "component"
                return "llm"  # treated as mutation+LLM path
            except Exception:
                pass
        # Legacy heuristic (workflow default before bandit).
        if parent.score < 0 and self.rng.random() < 0.10:
            return "redesign"
        if self.rng.random() < 0.15 and len(elites) >= 2:
            return "crossover"
        return "mutation"

    def _update_operator_bandit(self, results: List[Any]) -> None:
        """Credit operators from evaluated individuals (WF#17 rewards).

        D15 / A3 (Fase 1): when MUTALAMBDA_OPT_HEADROOM__BANDIT__ENABLED is on,
        the cost-aware reward (Δfitness / tokens) is used and per-arm LLM tokens
        are credited via bandit.update_cost_aware.
        """
        bandit = getattr(self.migration_bus, "operator_bandit", None)
        if bandit is None:
            return
        try:
            from operator_bandit import compute_cost_aware_reward, compute_operator_reward
        except Exception:
            return
        # A3 (Fase 1): when HEADROOM__BANDIT__ENABLED is on, switch to the
        # cost-aware reward (Δfitness / tokens) and credit per-arm LLM tokens.
        cost_aware = False
        try:
            from optimization_flags import get_optimization_flags

            cost_aware = bool(get_optimization_flags().enabled("headroom.bandit.enabled"))
        except Exception:
            cost_aware = False
        for ind, res in zip(self.population, results):
            op = getattr(ind, "operator", None) or getattr(ind, "creation_reason", None)
            if not op or op in {"seed", "laboratory"}:
                continue
            # Normalize labels to bandit arms
            if op == "mutation":
                op = "llm"
            syntax_fail = bool(res.timed_out or (res.stderr and "Syntax" in res.stderr))
            correct = bool(res.passed and res.fitness.correctness >= 1.0)
            parent_score = float(getattr(ind, "parent_score", float("-inf")))
            gain = 0.0
            improved = False
            if correct and parent_score != float("-inf"):
                gain = float(res.score - parent_score)
                improved = gain > 0
            elif correct and ind.score > float("-inf"):
                improved = True
            valid = correct and not syntax_fail
            delta_gain = max(0.0, gain) if improved else 0.0
            try:
                if cost_aware:
                    tokens = int(getattr(ind, "llm_tokens", 0) or 0)
                    reward = compute_cost_aware_reward(
                        syntax_or_security_failure=syntax_fail and not correct,
                        correct=correct,
                        improved=improved,
                        delta_fitness=delta_gain,
                        tokens=tokens,
                    )
                    bandit.update_cost_aware(
                        op,
                        reward,
                        valid=valid,
                        improved=improved,
                        tokens=tokens,
                    )
                else:
                    reward = compute_operator_reward(
                        syntax_or_security_failure=syntax_fail and not correct,
                        correct=correct,
                        improved=improved,
                        gain=delta_gain,
                    )
                    bandit.update(
                        op,
                        reward,
                        valid=valid,
                        improved=improved,
                        gain=gain,
                    )
            except Exception:
                pass

    def _mutate(self, code: str) -> str:
        """Legacy mutation (generic prompt). Use _mutate_with_context for LLM-guided mutation."""
        """Mutación híbrida: AST o LLM."""
        """Mutación híbrida: AST o LLM."""
        if self.rng.random() < 0.4:
            return ASTMutator.apply_random_mutation(code)

        prompt = (
            "Improve this Python function for correctness and efficiency. "
            "Return only valid Python code, no explanations:\n\n" + code
        )
        result = self.llm_fn(prompt)

        try:
            cached_parse(result)
            return result
        except SyntaxError:
            return code

    def _mutate_with_context(self, code: str, score: float, error_info: str = "") -> str:
        """Mutación informada: selector AST + prompt estricto + fallback AST."""
        candidate = self.core_engine.mutate_with_llm(
            code=code,
            score=score,
            error_info=error_info,
            llm_fn=self.llm_fn,
        )
        if candidate.strip() == code.strip():
            candidate = self._mutate(code)
        return self._dialectic_refine(code, candidate)

    def _redesign(self, code: str, score: float) -> str:
        """Rediseño radical dirigido por LLM para individuos fallidos."""
        redesigned = self.core_engine.redesign_with_llm(
            code=code,
            score=score,
            task="Repair correctness first, then improve algorithmic efficiency.",
            llm_fn=self.llm_fn,
        )
        candidate = redesigned if redesigned is not None else ASTMutator.apply_random_mutation(code)
        return self._dialectic_refine(code, candidate)

    def _crossover(self, parent_a: str, parent_b: str) -> str:
        """Recombina dos soluciones con LLM y fallback AST local."""
        generated = self.core_engine.crossover_with_llm(parent_a, parent_b, self.llm_fn)
        if generated is not None:
            return self._dialectic_refine(parent_a, generated)
        return ast_crossover(parent_a, parent_b)

    def _dialectic_refine(self, base_code: str, candidate_code: str) -> str:
        """Run optional dialectic synthesis before a candidate reaches sandbox."""
        engine = getattr(self.migration_bus, "dialectic_engine", None)
        if engine is None:
            return candidate_code
        return engine.refine(base_code, candidate_code, self.llm_fn)

    def _pattern_signature(self, code: str, _cache: Dict[str, str] = None) -> str:
        """Cache results by code_hash to avoid re-traversal."""
        """Compact AST shape signature for PatternMemory."""
        try:
            tree = cached_parse(code)
        except SyntaxError:
            return "syntax:error"
        names = [type(node).__name__ for node in ast.walk(tree)]
        return ",".join(names[:16])

    def recompute_local_best(self) -> None:
        """Recalcula local_best tras cambios externos al score."""
        if not self.population:
            return
        top = max(self.population, key=lambda ind: ind.score)
        if self.local_best is None or top.score > self.local_best.score:
            self.local_best = copy.deepcopy(top)

    def get_migrants(self, count: int) -> List[Individual]:
        """Devuelve una muestra aleatoria de la población actual."""
        if not self.population:
            return []
        return self.rng.sample(self.population, min(count, len(self.population)))

    def receive_migrant(self, individual: Individual) -> None:
        """Acepta un inmigrante sin reutilizar su score externo."""
        migrant = copy.deepcopy(individual)
        migrant.score = float("-inf")
        migrant.fitness = None
        migrant.passed = False

        if len(self.population) < self.config.population_size:
            self.population.append(migrant)
            return

        worst_idx = min(
            range(len(self.population)),
            key=lambda i: self.population[i].score,
        )
        self.population[worst_idx] = migrant

    def _build_child_candidate(
        self,
        *,
        parent: Individual,
        child_parents: List[Individual],
        mutated_code: str,
        strategy: str,
        candidate_index: int,
    ) -> Individual:
        if not self._workflow_enabled:
            child = Individual(code=mutated_code, tier="laboratory", record_lineage=True)
            if (
                self.migration_bus is not None
                and getattr(self.migration_bus, "lineage_graph", None) is not None
            ):
                child.parent_ids = [p.id for p in child_parents]
            child.creation_reason = strategy
            return child

        trace = ProtocolTrace(
            run_id=self._protocol_run_id,
            subject_id=(f"island-{self.id}-gen-{self.generation}-candidate-{candidate_index}"),
            metadata={
                "island_id": self.id,
                "generation": self.generation,
                "parent_ids": [p.id for p in child_parents],
                "strategy": strategy,
            },
        )
        base_code = parent.code
        attempts = self._workflow_max_retries + 1
        candidate_code = mutated_code

        for attempt in range(1, attempts + 1):
            trace.attempts = attempt
            attempt_strategy = strategy if attempt == 1 else f"{strategy}_retry"
            context: Dict[str, Any] = {
                "attempt": attempt,
                "strategy": attempt_strategy,
                "parent": parent,
                "candidate_code": candidate_code,
                "candidate_result": None,
            }
            workflow = ProtocolWorkflow(
                [
                    ProtocolStage("generate_candidate", self._stage_generate_candidate),
                    ProtocolStage("build_gate", self._stage_build_gate),
                    ProtocolStage("security_gate", self._stage_security_gate),
                    ProtocolStage("api_gate", self._stage_api_gate),
                    ProtocolStage("evaluate_candidate", self._stage_evaluate_candidate),
                    ProtocolStage("tests_gate", self._stage_tests_gate),
                    ProtocolStage("differential_gate", self._stage_differential_gate),
                    ProtocolStage("scientific_validation", self._stage_scientific_validation),
                    ProtocolStage("performance_gate", self._stage_performance_gate),
                    ProtocolStage("decision_gate", self._stage_decision_gate),
                ]
            )
            if workflow.execute(context, trace):
                result = context["candidate_result"]
                child = Individual(
                    code=context["candidate_code"],
                    tier="laboratory",
                    record_lineage=True,
                )
                child.score = result.score
                child.fitness = result.fitness
                child.passed = bool(
                    result.passed
                    and result.fitness.correctness >= self._workflow_correctness_threshold
                )
                child.creation_reason = attempt_strategy
                if (
                    self.migration_bus is not None
                    and getattr(self.migration_bus, "lineage_graph", None) is not None
                ):
                    child.parent_ids = [p.id for p in child_parents]
                child.workflow_trace = trace.to_dict()
                self._emit_protocol_trace(trace)
                return child

            candidate_code = ASTMutator.apply_random_mutation(base_code)
            logger.debug(
                "[run=%s] island=%d gen=%d candidate retry=%d decision=%s",
                self._protocol_run_id,
                self.id,
                self.generation,
                attempt,
                trace.decision,
            )

        trace.decision = "reject"
        self._emit_protocol_trace(trace)
        child = Individual(code=base_code, tier=parent.tier, record_lineage=True)
        child.score = parent.score
        child.fitness = copy.deepcopy(parent.fitness)
        child.passed = parent.passed
        child.creation_reason = f"{strategy}_rejected"
        if (
            self.migration_bus is not None
            and getattr(self.migration_bus, "lineage_graph", None) is not None
        ):
            child.parent_ids = [p.id for p in child_parents]
        child.workflow_trace = trace.to_dict()
        return child

    def _stage_generate_candidate(self, context: Dict[str, Any]):
        code = context["candidate_code"]
        attempt = context["attempt"]
        strategy = context["strategy"]
        return make_stage_result(
            "generate_candidate",
            PASS,
            f"{strategy} generated candidate",
            metadata={"attempt": attempt, "strategy": strategy},
            artifacts={"candidate_ref": artifact_ref(code)},
        )

    def _stage_build_gate(self, context: Dict[str, Any]):
        attempt = context["attempt"]
        code = context["candidate_code"]
        stage_start = time.perf_counter()
        try:
            cached_parse(code)
            compile(code, "<candidate>", "exec")
            return make_stage_result(
                "build_gate",
                PASS,
                "candidate parses and compiles",
                metadata={"attempt": attempt},
                artifacts={"candidate_ref": artifact_ref(code)},
                started_at=stage_start,
            )
        except SyntaxError as exc:
            return make_stage_result(
                "build_gate",
                RETRYABLE_FAIL,
                f"syntax error: {exc.msg}",
                metadata={"attempt": attempt},
                artifacts={"candidate_ref": artifact_ref(code)},
                started_at=stage_start,
            )

    def _stage_security_gate(self, context: Dict[str, Any]):
        code = context["candidate_code"]
        attempt = context["attempt"]
        findings = security_findings(code)
        if findings and self._workflow_enforce_security:
            return make_stage_result(
                "security_gate",
                RETRYABLE_FAIL,
                ", ".join(findings),
                metadata={"attempt": attempt, "findings": findings},
                artifacts={"candidate_ref": artifact_ref(code)},
            )
        return make_stage_result(
            "security_gate",
            PASS,
            "no high-confidence security findings",
            metadata={"attempt": attempt, "findings": findings},
            artifacts={"candidate_ref": artifact_ref(code)},
        )

    def _stage_api_gate(self, context: Dict[str, Any]):
        """Reject candidates that break the baseline public API (ML-F03)."""
        code = context["candidate_code"]
        attempt = context["attempt"]
        if not self._enforce_api_fingerprint or not self._baseline_code:
            return make_stage_result(
                "api_gate",
                PASS,
                "api fingerprint gate disabled or no baseline",
                metadata={"attempt": attempt, "enforced": False},
                artifacts={"candidate_ref": artifact_ref(code)},
            )
        try:
            from mutalambda_security.api_fingerprint import compare_api, extract_api_fingerprint

            base_fp = extract_api_fingerprint(self._baseline_code)
            cand_fp = extract_api_fingerprint(code)
            result = compare_api(base_fp, cand_fp, policy=self._api_policy)
            context["api_result"] = result
            if not result.compatible:
                return make_stage_result(
                    "api_gate",
                    RETRYABLE_FAIL,
                    "api fingerprint incompatible",
                    metadata={
                        "attempt": attempt,
                        "policy": self._api_policy,
                        **result.to_dict(),
                    },
                    artifacts={"candidate_ref": artifact_ref(code)},
                )
            return make_stage_result(
                "api_gate",
                PASS,
                "api fingerprint compatible",
                metadata={"attempt": attempt, "policy": self._api_policy},
                artifacts={"candidate_ref": artifact_ref(code)},
            )
        except Exception as exc:
            return make_stage_result(
                "api_gate",
                RETRYABLE_FAIL,
                f"api gate error: {exc}",
                metadata={"attempt": attempt},
                artifacts={"candidate_ref": artifact_ref(code)},
            )

    def _stage_evaluate_candidate(self, context: Dict[str, Any]):
        code = context["candidate_code"]
        attempt = context["attempt"]
        stage_start = time.perf_counter()
        result = self.evaluator.evaluate_batch([code])[0]
        context["candidate_result"] = result
        return make_stage_result(
            "evaluate_candidate",
            PASS,
            "sandbox evaluation complete",
            metadata={
                "attempt": attempt,
                "score": round(result.score, 6),
                "correctness": round(result.fitness.correctness, 6),
                "timed_out": result.timed_out,
            },
            artifacts={"candidate_ref": artifact_ref(code)},
            started_at=stage_start,
        )

    def _stage_tests_gate(self, context: Dict[str, Any]):
        result = context["candidate_result"]
        attempt = context["attempt"]
        status = PASS
        message = "candidate passed correctness gate"
        if not result.passed or result.fitness.correctness < self._workflow_correctness_threshold:
            status = RETRYABLE_FAIL
            message = "sandbox/tests gate failed"
        return make_stage_result(
            "tests_gate",
            status,
            message,
            metadata={
                "attempt": attempt,
                "passed": result.passed,
                "correctness": round(result.fitness.correctness, 6),
            },
            artifacts={"stderr_preview": result.stderr[:120]},
        )

    def _stage_differential_gate(self, context: Dict[str, Any]):
        """Compare candidate vs baseline on the same inputs (ML-M03)."""
        code = context["candidate_code"]
        attempt = context["attempt"]
        if not self._enforce_differential or not self._baseline_code:
            return make_stage_result(
                "differential_gate",
                PASS,
                "differential gate disabled or no baseline",
                metadata={"attempt": attempt, "enforced": False},
                artifacts={"candidate_ref": artifact_ref(code)},
            )
        try:
            from mutalambda_core.differential import differential_test

            cases = list(getattr(self.evaluator, "test_cases", []) or [])
            diff = differential_test(self._baseline_code, code, cases)
            context["differential_result"] = diff
            if not diff.equivalent:
                return make_stage_result(
                    "differential_gate",
                    RETRYABLE_FAIL,
                    f"differential mismatch {diff.mismatches}/{diff.compared}",
                    metadata={"attempt": attempt, **diff.to_dict()},
                    artifacts={"candidate_ref": artifact_ref(code)},
                )
            return make_stage_result(
                "differential_gate",
                PASS,
                f"differential OK ({diff.compared} cases)",
                metadata={"attempt": attempt, "compared": diff.compared},
                artifacts={"candidate_ref": artifact_ref(code)},
            )
        except Exception as exc:
            return make_stage_result(
                "differential_gate",
                RETRYABLE_FAIL,
                f"differential error: {exc}",
                metadata={"attempt": attempt},
                artifacts={"candidate_ref": artifact_ref(code)},
            )

    def _stage_scientific_validation(self, context: Dict[str, Any]):
        """Scientific Validation Layer gate.

        Opt-in gate between tests/differential and performance. When scientific
        validation is disabled it is a no-op PASS. A hard invariant failure yields
        FAIL (candidate rejected per PDF: 'Falla hard -> FAIL')."""
        result = context.get("candidate_result")
        context["eval_result"] = result
        context["scientific_config"] = self._scientific_config
        if run_scientific_validation_stage is None:
            return make_stage_result(
                "scientific_validation",
                PASS,
                "scientific validation unavailable",
                metadata={"scientific_score": 1.0, "available": False},
            )
        stage_result = run_scientific_validation_stage(context)
        if result is not None:
            score = stage_result.metadata.get("scientific_score", 1.0)
            result.metrics["scientific_score"] = score
            result.scientific_score = score
        return stage_result

    def _stage_performance_gate(self, context: Dict[str, Any]):
        result = context["candidate_result"]
        parent = context["parent"]
        attempt = context["attempt"]
        score_delta = result.score - parent.score
        status = PASS
        message = "candidate accepted by performance gate"
        if self._workflow_require_score_improvement and score_delta < 0:
            status = RETRYABLE_FAIL
            message = "candidate regressed versus parent"
        return make_stage_result(
            "performance_gate",
            status,
            message,
            metadata={
                "attempt": attempt,
                "score_delta": round(score_delta, 6),
                "parent_score": round(parent.score, 6),
                "candidate_score": round(result.score, 6),
            },
            artifacts={"candidate_ref": artifact_ref(context["candidate_code"])},
        )

    def _stage_decision_gate(self, context: Dict[str, Any]):
        result = context["candidate_result"]
        return make_stage_result(
            "decision_gate",
            PASS,
            "promote candidate",
            metadata={
                "candidate_score": round(result.score, 6),
                "correctness": round(result.fitness.correctness, 6),
            },
            artifacts={"candidate_ref": artifact_ref(context["candidate_code"])},
        )

    def _emit_protocol_trace(self, trace: ProtocolTrace) -> None:
        if self._protocol_trace_sink is not None:
            self._protocol_trace_sink(trace)
