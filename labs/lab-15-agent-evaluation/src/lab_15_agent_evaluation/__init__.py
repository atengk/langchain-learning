"""Lab 15：Agent 四维自动化评测与模型/Prompt A/B 回归基准实验单元。

@author Ateng
@since 2026-12-22
"""

from lab_15_agent_evaluation.agent import (
    PROMPT_VARIANTS,
    build_ops_triage_agent,
    invoke_triage_case,
    sanitize_business_trajectory,
)
from lab_15_agent_evaluation.evaluator import (
    DEFAULT_DATASET_PATH,
    build_reference_messages,
    compare_ab_variants,
    evaluate_agent_dataset,
    evaluate_deterministic_outcome,
    evaluate_trajectory_modes,
    evaluate_trajectory_with_agentevals_judge,
    evaluate_with_rubric_judge,
    load_eval_dataset,
)
from lab_15_agent_evaluation.schemas import (
    ABComparisonReport,
    CaseEvalResult,
    CaseQuadrant,
    DeterministicCheckResult,
    EvalBenchmarkCase,
    EvalMode,
    JudgeScorecard,
    ModelTier,
    OpsTriageAdvice,
    PromptVariant,
    ReferenceToolCall,
    RiskLevel,
    TrajectoryMatchMode,
    TrajectoryMatchScores,
    TriageAction,
    VariantEvalReport,
    VariantSpec,
)
from lab_15_agent_evaluation.tools import (
    OPS_TRIAGE_TOOLS,
    fetch_service_metrics,
    lookup_runbook_policy,
    query_recent_deploys,
)

__all__ = [
    "ABComparisonReport",
    "CaseEvalResult",
    "CaseQuadrant",
    "DEFAULT_DATASET_PATH",
    "DeterministicCheckResult",
    "EvalBenchmarkCase",
    "EvalMode",
    "JudgeScorecard",
    "ModelTier",
    "OPS_TRIAGE_TOOLS",
    "OpsTriageAdvice",
    "PROMPT_VARIANTS",
    "PromptVariant",
    "ReferenceToolCall",
    "RiskLevel",
    "TrajectoryMatchMode",
    "TrajectoryMatchScores",
    "TriageAction",
    "VariantEvalReport",
    "VariantSpec",
    "build_ops_triage_agent",
    "build_reference_messages",
    "compare_ab_variants",
    "evaluate_agent_dataset",
    "evaluate_deterministic_outcome",
    "evaluate_trajectory_modes",
    "evaluate_trajectory_with_agentevals_judge",
    "evaluate_with_rubric_judge",
    "fetch_service_metrics",
    "invoke_triage_case",
    "load_eval_dataset",
    "lookup_runbook_policy",
    "query_recent_deploys",
    "sanitize_business_trajectory",
]
