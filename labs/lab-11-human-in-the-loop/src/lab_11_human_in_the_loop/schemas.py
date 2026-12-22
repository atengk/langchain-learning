"""Lab 11 强类型领域模型、状态定义与运行报告契约。

覆盖：
- 原生 `StateGraph` 变更审批的 `ChangePlan`、`ChangeApprovalDecision`（直接用作 `interrupt`
  的 `response_schema`）、`ExecutionReceipt` 与 `ChangeApprovalState`；
- 高层 `HumanInTheLoopMiddleware` 对照轨与 Rich CLI 报告模型。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field, model_validator

ModelTier = Literal["fast", "smart"]
ScenarioName = Literal["native", "middleware", "all"]
ChangeEnvironment = Literal["staging", "prod"]
ChangeRiskLevel = Literal["low", "medium", "high"]
ApprovalAction = Literal["approve", "edit", "reject"]
WorkflowStatus = Literal["executed", "aborted"]
NativeStepPhase = Literal[
    "interrupt",
    "invalid_resume_rejected",
    "resumed",
    "idempotent_replay",
]


# region hitl-schemas
class ChangePlanDraft(BaseModel):
    """模型在 `draft_change_plan` 节点生成的结构化变更草案。"""

    target_replicas: int = Field(ge=1, le=50, description="目标副本数（1-50）")
    canary_percent: int = Field(ge=5, le=100, description="首批灰度流量比例（5-100%）")
    risk_level: ChangeRiskLevel = Field(description="变更风险等级")
    summary: str = Field(min_length=4, description="简洁中文变更摘要与回滚要点")


class ChangePlan(BaseModel):
    """附带唯一变更单号与幂等键的待审批/待执行生产变更计划。"""

    change_id: str = Field(min_length=3, description="业务变更单编号")
    idempotency_key: str = Field(min_length=3, description="下游幂等执行键（含计划版本号）")
    plan_version: int = Field(ge=1, description="方案版本号，每次驳回重拟递增")
    service: str = Field(min_length=2, description="目标微服务名称")
    environment: ChangeEnvironment = Field(description="目标发布环境")
    target_replicas: int = Field(ge=1, le=50, description="目标副本数")
    canary_percent: int = Field(ge=5, le=100, description="首批灰度流量比例")
    risk_level: ChangeRiskLevel = Field(description="评估风险等级")
    summary: str = Field(min_length=4, description="变更摘要")


class ChangeApprovalDecision(BaseModel):
    """直接传入 `interrupt(..., response_schema=ChangeApprovalDecision)` 的强类型人工决策。"""

    action: ApprovalAction = Field(description="人工审批决策：approve / edit / reject")
    edited_replicas: int | None = Field(
        default=None,
        ge=1,
        le=50,
        description="当 action='edit' 时修正后的目标副本数",
    )
    edited_canary_percent: int | None = Field(
        default=None,
        ge=5,
        le=100,
        description="当 action='edit' 时修正后的灰度比例",
    )
    reviewer: str = Field(min_length=1, description="审批人标识")
    reason: str = Field(default="", description="审批说明或驳回理由")

    @model_validator(mode="after")
    def _validate_action_constraints(self) -> ChangeApprovalDecision:
        if self.action == "reject" and not self.reason.strip():
            raise ValueError("驳回变更（reject）时必须填写 reason 说明驳回理由。")
        if (
            self.action == "edit"
            and self.edited_replicas is None
            and self.edited_canary_percent is None
        ):
            raise ValueError(
                "修正变更（edit）时必须至少提供 edited_replicas 或 edited_canary_percent。"
            )
        return self


class ExecutionReceipt(BaseModel):
    """独立 `execute_change` 节点经幂等账本返回的变更执行回执。"""

    change_id: str
    idempotency_key: str
    service: str
    environment: ChangeEnvironment
    applied_replicas: int
    applied_canary_percent: int
    execution_count: int = Field(ge=1, description="该幂等键对应的真实副作用执行次数")
    deduplicated: bool = Field(description="本次调用是否命中幂等去重缓存而非重复执行")
    note: str


class ChangeApprovalState(TypedDict, total=False):
    """Lab 11 主轨 4 节点 `StateGraph` 共享状态契约。

    为兼容 `LANGGRAPH_STRICT_MSGPACK=true` 严格反序列化与跨版本演进，
    持久化进检查点的复合字段统一存为 JSON 安全 `dict`，在节点边界通过 Pydantic 强校验还原。
    """

    change_id: str
    service: str
    environment: ChangeEnvironment
    request_summary: str
    max_replan: int
    plan_version: int
    replan_count: int
    last_rejection_reason: str
    plan: dict[str, Any] | None
    decision: dict[str, Any] | None
    receipt: dict[str, Any] | None
    status: WorkflowStatus
    final_summary: str
    audit_trace: Annotated[list[str], operator.add]


# endregion hitl-schemas


class NativeApprovalStep(BaseModel):
    """记录主轨工作流中每一次中断、非法重填拦截、合法恢复或幂等重放步骤。"""

    step: int
    phase: NativeStepPhase
    detail: str


class NativeApprovalReport(BaseModel):
    """主轨原生 `interrupt(response_schema)` 与幂等执行工作流的结构化报告。"""

    thread_id: str
    storage_backend: str
    status: WorkflowStatus
    plan_version: int
    replan_count: int
    response_schema_title: str
    invalid_resume_caught: bool
    invalid_resume_error: str
    final_plan: ChangePlan
    receipt: ExecutionReceipt | None
    replay_receipt: ExecutionReceipt | None
    ledger_execution_count: int
    audit_trace: list[str]
    steps: list[NativeApprovalStep]
    final_summary: str


class MiddlewareToolRecord(BaseModel):
    """记录对照轨 `HumanInTheLoopMiddleware` 中每轮工具调用的门控与决策结果。"""

    turn_label: str
    tool_name: str
    environment: str
    interrupted: bool
    interrupt_id: str | None = None
    has_response_schema: bool = False
    decision_type: str
    decision_label: str = ""
    tool_output: str


class MiddlewareHitlReport(BaseModel):
    """对照轨 `HumanInTheLoopMiddleware(interrupt_mode="per_call", when=...)` 工作流报告。"""

    thread_id: str
    storage_backend: str
    records: list[MiddlewareToolRecord]
    applied_changes: list[str]
    final_summary: str
