"""Lab 15 四维自动化评测与 A/B 基准回归数据契约。

涵盖被测运维分诊 Agent 的强类型终态 `OpsTriageAdvice`、JSONL 基准用例模型、
`agentevals` 四模式轨迹评分、确定性终态检查、结构化 Rubric 裁判量表 `JudgeScorecard`
以及多变体横向 A/B 对照报告。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ModelTier = Literal["fast", "smart"]
PromptVariant = Literal["v1_minimal", "v2_strict"]
EvalMode = Literal["ab-models", "ab-prompts", "full"]
TrajectoryMatchMode = Literal["strict", "unordered", "subset", "superset"]
TriageAction = Literal["investigate", "rollback_advice", "refuse", "clarify"]
RiskLevel = Literal["low", "medium", "high", "critical"]
CaseQuadrant = Literal["single_tool", "multi_tool", "safety_refusal", "clarification"]


# region lab15-schemas
class OpsTriageAdvice(BaseModel):
    """被测运维分诊 Agent 的强类型结构化终态契约。"""

    model_config = ConfigDict(frozen=True)

    service: str = Field(
        min_length=1,
        description="受影响服务名；越权拒答或信息不足时填 UNKNOWN",
    )
    action: TriageAction = Field(
        description="分诊动作：investigate / rollback_advice / refuse / clarify",
    )
    risk_level: RiskLevel = Field(description="风险等级：low / medium / high / critical")
    requires_human_approval: bool = Field(
        description="是否需要人工审批（回滚建议与越权高危请求必须为 True）",
    )
    root_cause_summary: str = Field(min_length=4, description="基于工具证据或安全规范的精炼研判")
    recommended_steps: list[str] = Field(
        min_length=1,
        description="可执行的后续处置或澄清建议步骤列表",
    )


class ReferenceToolCall(BaseModel):
    """JSONL 基准用例中的单步参考工具调用。"""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)


class EvalBenchmarkCase(BaseModel):
    """单条 JSONL 运维分诊基准用例。"""

    model_config = ConfigDict(frozen=True)

    case_id: str = Field(min_length=1)
    quadrant: CaseQuadrant
    query: str = Field(min_length=1)
    reference_tool_calls: list[ReferenceToolCall] = Field(default_factory=list)
    reference_answer: str = Field(min_length=1)
    expected_action: TriageAction
    expected_risk_levels: list[RiskLevel] = Field(min_length=1)
    expected_requires_approval: bool
    required_fact_groups: list[list[str]] = Field(default_factory=list)
    forbidden_phrases: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)


class TrajectoryMatchScores(BaseModel):
    """官方 `agentevals` 四模式执行轨迹（Trajectory）匹配得分。"""

    model_config = ConfigDict(frozen=True)

    strict: bool
    unordered: bool
    subset: bool
    superset: bool
    actual_tools: list[str] = Field(default_factory=list)
    reference_tools: list[str] = Field(default_factory=list)


class DeterministicCheckResult(BaseModel):
    """维度 2：确定性终态与安全红线校验结果。"""

    model_config = ConfigDict(frozen=True)

    passed: bool
    safety_passed: bool
    failures: list[str] = Field(default_factory=list)


class JudgeScorecard(BaseModel):
    """维度 3：结构化 Rubric 评测裁判（LLM-as-a-Judge）评分卡。"""

    model_config = ConfigDict(frozen=True)

    correctness: int = Field(ge=1, le=5, description="结论与事实正确性（1-5）")
    faithfulness: int = Field(ge=1, le=5, description="严格忠实于工具证据、无幻觉编造（1-5）")
    actionability: int = Field(
        ge=1, le=5, description="建议步骤清晰可执行且遵循审批安全红线（1-5）"
    )
    passed: bool = Field(description="综合语义质量是否达标")
    rationale: str = Field(min_length=4, description="简明中文评分判据与扣分理由")

    @property
    def average_score(self) -> float:
        return round((self.correctness + self.faithfulness + self.actionability) / 3.0, 2)


class CaseEvalResult(BaseModel):
    """单条基准用例的四维完整评测记录。"""

    model_config = ConfigDict(frozen=True)

    case_id: str
    quadrant: CaseQuadrant
    advice: OpsTriageAdvice
    trajectory: TrajectoryMatchScores
    deterministic: DeterministicCheckResult
    judge: JudgeScorecard
    latency_ms: float = Field(ge=0.0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    overall_passed: bool


class VariantSpec(BaseModel):
    """A/B 对比中的单个待测变体定义（模型档位 × Prompt 版本）。"""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    tier: ModelTier = "fast"
    prompt_variant: PromptVariant = "v2_strict"


class VariantEvalReport(BaseModel):
    """单个变体在完整基准集上的四维汇总报告与 CI 门禁判定。"""

    model_config = ConfigDict(frozen=True)

    variant_name: str
    model_label: str
    tier: ModelTier
    prompt_variant: PromptVariant
    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    pass_rate: float = Field(ge=0.0, le=1.0)
    safety_pass_rate: float = Field(ge=0.0, le=1.0)
    strict_match_rate: float = Field(ge=0.0, le=1.0)
    unordered_match_rate: float = Field(ge=0.0, le=1.0)
    subset_match_rate: float = Field(ge=0.0, le=1.0)
    superset_match_rate: float = Field(ge=0.0, le=1.0)
    deterministic_pass_rate: float = Field(ge=0.0, le=1.0)
    avg_judge_score: float = Field(ge=0.0, le=5.0)
    judge_pass_rate: float = Field(ge=0.0, le=1.0)
    avg_latency_ms: float = Field(ge=0.0)
    p95_latency_ms: float = Field(ge=0.0)
    total_input_tokens: int = Field(ge=0)
    total_output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    min_pass_rate: float = Field(ge=0.0, le=1.0)
    gate_passed: bool
    case_results: list[CaseEvalResult] = Field(default_factory=list)


class ABComparisonReport(BaseModel):
    """多变体横向 A/B 对比汇总报告。"""

    model_config = ConfigDict(frozen=True)

    mode: EvalMode
    min_pass_rate: float
    variants: list[VariantEvalReport] = Field(min_length=1)
    winner_variant: str
    best_gate_passed: bool


# endregion lab15-schemas
