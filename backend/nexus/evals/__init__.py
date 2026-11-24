"""Evaluation arena: deterministic graders, pass@k/pass^k, bootstrap CI, permutation tests, and self-benchmark."""

from nexus.evals.arena import (
    EvalArena,
    bootstrap_ci_95,
    compute_pass_at_k,
    compute_pass_power_k,
    evaluate_grader,
    paired_permutation_test,
    run_self_benchmark,
    serialize_eval_run,
)

__all__ = [
    "EvalArena",
    "bootstrap_ci_95",
    "compute_pass_at_k",
    "compute_pass_power_k",
    "evaluate_grader",
    "paired_permutation_test",
    "run_self_benchmark",
    "serialize_eval_run",
]
