"""OpsPilot 综合实战强类型领域模型与 JSON 安全图状态契约。

覆盖全链路领域契约（供第 6 篇 4 篇递进实战复用）：
- 告警受理（IncidentAlert）与分诊单（TriageBrief）；
- 状态隔离专家子图归并结论（TelemetryFinding、RunbookEvidence）；
- 受控应急方案（RemediationPlan）、人工三态审批（ApprovalDecision）；
- 幂等变更与健康复验回执（ExecutionReceipt）、终态审计复盘（PostmortemReport）；
- 兼容严格 msgpack 检查点反序列化的 JSON 安全图状态（OpsPilotState）。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

ServiceId = Literal["payment-gateway", "order-dispatch", "inventory-service"]
SeverityLevel = Literal["P0", "P1", "P2", "P3"]
HealthStatus = Literal["healthy", "degraded", "critical"]
ChangeAction = Literal[
    "rollback_release",
    "scale_replicas",
    "update_pool_config",
    "drain_canary",
]
RiskLevel = Literal["low", "medium", "high"]
ApprovalAction = Literal["approve", "edit", "reject"]
WorkflowStatus = Literal["resolved", "aborted", "escalated"]
DocType = Literal["architecture", "runbook", "postmortem"]

ALLOWED_SERVICES: tuple[ServiceId, ...] = (
    "payment-gateway",
    "order-dispatch",
    "inventory-service",
)
ALLOWED_CHANGE_ACTIONS: tuple[ChangeAction, ...] = (
    "rollback_release",
    "scale_replicas",
    "update_pool_config",
    "drain_canary",
)
ACTION_ALLOWED_PARAM_KEYS: dict[ChangeAction, frozenset[str]] = {
    "rollback_release": frozenset({"target_version"}),
    "scale_replicas": frozenset({"replicas", "canary_percent"}),
    "update_pool_config": frozenset({"pool_size", "rate_limit_rps"}),
    "drain_canary": frozenset({"canary_percent"}),
}
ALLOWED_EDITABLE_PARAM_KEYS: frozenset[str] = frozenset().union(*ACTION_ALLOWED_PARAM_KEYS.values())


# region opspilot-schemas
class IncidentAlert(BaseModel):
    """接入 OpsPilot 主图的标准化告警事件。"""

    model_config = ConfigDict(frozen=True)

    incident_id: str = Field(min_length=3, description="全局唯一告警单编号")
    service: ServiceId = Field(description="目标受影响微服务 ID")
    alert_summary: str = Field(min_length=4, description="告警核心现象与错误码摘要")
    severity: SeverityLevel = Field(default="P1", description="告警严重级别")
    tenant_id: str = Field(default="default", min_length=1, description="触发告警的租户标识")


class TriageBrief(BaseModel):
    """分诊编排节点结合历史复盘产出的精简分诊单。"""

    incident_id: str
    service: ServiceId
    severity: SeverityLevel
    suspected_domain: str = Field(min_length=2, description="初步怀疑故障域")
    recalled_postmortems: list[str] = Field(
        default_factory=list,
        description="从长期记忆存储语义召回的历史成功复盘标识",
    )
    investigation_focus: list[str] = Field(
        default_factory=list,
        description="派发给双并行专家子图的重点排查清单",
    )


class TelemetryFinding(BaseModel):
    """遥测调查子图经 MCP 采集后向父图归并的精简强类型结论。"""

    service: ServiceId
    health_status: HealthStatus
    p99_latency_ms: int = Field(ge=0)
    error_rate_pct: float = Field(ge=0.0, le=100.0)
    active_version: str = Field(min_length=1)
    recent_deployment: str = Field(default="")
    key_errors: list[str] = Field(default_factory=list)
    summary: str = Field(min_length=4)


class RunbookCitation(BaseModel):
    """向量知识库混合检索与精排命中的单条可溯源引用。"""

    doc_id: str = Field(min_length=1)
    section: str = Field(min_length=1)
    doc_type: DocType
    score: float = Field(ge=0.0)

    def format_ref(self) -> str:
        """返回标准 `[doc_id#section]` 引用字符串。"""
        return f"{self.doc_id}#{self.section}"


class RunbookEvidence(BaseModel):
    """处置手册调研子图经 Agentic RAG 校验后向父图归并的证据摘要。"""

    service: ServiceId
    grounded: bool = Field(description="是否命中高相关权威处置依据")
    citations: list[RunbookCitation] = Field(default_factory=list)
    recommended_action: ChangeAction | None = Field(
        default=None,
        description="Runbook 建议的受控变更动作（若仅需升级人工排查则为 None）",
    )
    key_steps: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    summary: str = Field(min_length=4)


class RemediationPlan(BaseModel):
    """应急规划节点生成的带版本号与幂等键的受控处置方案。"""

    incident_id: str = Field(min_length=3)
    plan_version: int = Field(ge=1)
    idempotency_key: str = Field(min_length=3)
    service: ServiceId
    action: ChangeAction | None = Field(
        default=None,
        description="受控变更白名单动作；requires_execution=False 时可为 None",
    )
    params: dict[str, Any] = Field(default_factory=dict)
    risk_level: RiskLevel
    requires_execution: bool = Field(
        default=True,
        description="是否需要进入人工审批并执行受控生产变更",
    )
    rationale: str = Field(min_length=4)
    rollback_steps: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_execution_action(self) -> RemediationPlan:
        if self.requires_execution:
            if self.action is None:
                raise ValueError("当 requires_execution=True 时必须指定白名单受控动作 action。")
            allowed_keys = ACTION_ALLOWED_PARAM_KEYS[self.action]
            illegal_keys = set(self.params) - allowed_keys
            if illegal_keys:
                bad = ", ".join(sorted(illegal_keys))
                ok = ", ".join(sorted(allowed_keys))
                raise ValueError(
                    f"受控动作 {self.action!r} 的 params 包含非白名单键：{bad}（仅允许 {ok}）。"
                )
        return self


class ApprovalDecision(BaseModel):
    """传入 `interrupt(..., response_schema=ApprovalDecision)` 的强类型人工审批决策。"""

    action: ApprovalAction = Field(description="人工审批动作：approve / edit / reject")
    edited_params: dict[str, Any] | None = Field(
        default=None,
        description="当 action='edit' 时允许修正的受控参数白名单子集",
    )
    reviewer: str = Field(min_length=1, description="审批人标识")
    reason: str = Field(default="", description="审批说明或驳回理由")

    @model_validator(mode="after")
    def _validate_decision_constraints(self) -> ApprovalDecision:
        if self.action == "reject" and not self.reason.strip():
            raise ValueError("驳回方案（reject）时必须填写 reason 说明驳回理由。")
        if self.action == "edit":
            if not self.edited_params:
                raise ValueError("修正方案（edit）时必须提供非空 edited_params。")
            illegal_keys = set(self.edited_params) - ALLOWED_EDITABLE_PARAM_KEYS
            if illegal_keys:
                allowed = ", ".join(sorted(ALLOWED_EDITABLE_PARAM_KEYS))
                bad = ", ".join(sorted(illegal_keys))
                raise ValueError(f"edited_params 包含非白名单受控参数：{bad}（仅允许 {allowed}）。")
        return self


class HealthVerification(BaseModel):
    """变更执行后经只读遥测 MCP 复验得到的服务健康翻转证据。"""

    before_status: HealthStatus
    after_status: HealthStatus
    verified_healthy: bool
    p99_latency_ms: int = Field(ge=0)
    error_rate_pct: float = Field(ge=0.0, le=100.0)
    active_version: str = Field(min_length=1)


class ExecutionReceipt(BaseModel):
    """独立变更执行节点经双重幂等防线与遥测复验产出的执行回执。"""

    incident_id: str
    idempotency_key: str
    service: ServiceId
    action: ChangeAction
    applied_params: dict[str, Any] = Field(default_factory=dict)
    execution_count: int = Field(ge=1, description="该幂等键实际落库执行的真实副作用次数")
    deduplicated: bool = Field(description="本次调用是否命中幂等去重而非重复执行")
    health_verification: HealthVerification
    note: str


class PostmortemReport(BaseModel):
    """全终态统一留痕的结构化审计复盘报告。"""

    incident_id: str
    service: ServiceId
    status: WorkflowStatus
    root_cause: str = Field(min_length=4)
    timeline: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    execution_receipt: ExecutionReceipt | None = None
    lessons_learned: list[str] = Field(default_factory=list)
    memory_written: bool = Field(
        default=False,
        description="是否满足 resolved + 健康复验门控并成功写入长期记忆存储",
    )
    memory_namespace: list[str] = Field(default_factory=list)


# endregion opspilot-schemas


# region opspilot-state
class OpsPilotState(TypedDict, total=False):
    """OpsPilot 5 节点主干图共享状态契约。

    为兼容 `LANGGRAPH_STRICT_MSGPACK=true` 严格反序列化与跨版本检查点回放，
    持久化进检查点的复合领域模型统一存为 JSON 安全 `dict`，在节点边界经 Pydantic 校验还原。
    """

    incident_id: str
    tenant_id: str
    alert: dict[str, Any]
    triage: dict[str, Any] | None
    telemetry: dict[str, Any] | None
    runbook: dict[str, Any] | None
    plan: dict[str, Any] | None
    approval_decision: dict[str, Any] | None
    execution_receipt: dict[str, Any] | None
    postmortem: dict[str, Any] | None
    plan_version: int
    replan_count: int
    max_replan: int
    last_rejection_reason: str
    status: WorkflowStatus
    trace_log: Annotated[list[str], operator.add]


# endregion opspilot-state


class RuntimeProbeReport(BaseModel):
    """Ticket 1 领域底座端到端探活报告（供 CLI 实跑展示与自动化验收）。"""

    storage_backend: str
    milvus_backend: str
    cache_backend: str
    collection_name: str
    indexed_doc_count: int = Field(ge=1)
    indexed_chunk_count: int = Field(ge=1)
    bare_path_rejected_error: str
    telemetry_url: str
    discovered_tools: list[str] = Field(default_factory=list)
    top_search_citations: list[str] = Field(default_factory=list)
    before_health: HealthStatus
    after_health: HealthStatus
    illegal_action_rejected: str
    first_execution_count: int = Field(ge=1)
    replay_execution_count: int = Field(ge=1)
    replay_deduplicated: bool
