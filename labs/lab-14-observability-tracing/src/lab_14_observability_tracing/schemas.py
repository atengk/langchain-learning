"""Lab 14 强类型数据契约与图状态定义。

覆盖发布前变更巡检入参、单条 Span 耗时统计条目、跨中断可观测诊断报告与状态机 State。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field

ModelTier = Literal["fast", "smart"]
ScenarioName = Literal["diagnose", "offline-assert"]
ReleaseStatus = Literal["released", "rejected"]
ApprovalAction = Literal["approve", "reject"]


# region lab14-schemas
class ReleaseChangeRequest(BaseModel):
    """发布前变更巡检任务输入契约。"""

    model_config = ConfigDict(frozen=True)

    service: str = Field(min_length=1, description="目标发布服务名称")
    version: str = Field(min_length=1, description="目标发布版本号")
    change_summary: str = Field(min_length=1, description="本次变更核心内容摘要")
    operator: str = Field(default="sre-oncall", min_length=1, description="发起变更的值班工程师")


class SpanTimingEntry(BaseModel):
    """单条 OpenInference Span 的耗时与层级诊断条目。"""

    model_config = ConfigDict(frozen=True)

    name: str
    span_kind: str
    duration_ms: float = Field(ge=0.0)
    share_pct: float = Field(ge=0.0)
    status: str
    has_parent: bool


class TraceDiagnosisReport(BaseModel):
    """可观测慢节点诊断与跨中断单 Trace 串联汇总报告。"""

    model_config = ConfigDict(frozen=True)

    service: str
    version: str
    thread_id: str
    status: ReleaseStatus
    langfuse_trace_id: str
    round1_langfuse_trace_ids: list[str]
    round2_langfuse_trace_ids: list[str]
    cross_interrupt_trace_unified: bool
    openinference_span_count: int
    langfuse_span_count: int
    span_timings: list[SpanTimingEntry]
    top_slow_nodes: list[SpanTimingEntry]
    slowest_tool_name: str
    canary_attempts: int
    canary_retries: int
    redaction_verified: bool
    audit_summary: str
    release_bulletin: str
    phoenix_exported: bool
    langfuse_exported: bool


class ReleaseAuditState(TypedDict, total=False):
    """发布前变更巡检与人工审批状态机共享状态（仅存 JSON 安全字段）。"""

    service: str
    version: str
    change_summary: str
    operator: str
    manifest_report: dict[str, Any]
    migration_profile: dict[str, Any]
    canary_probe: dict[str, Any]
    audit_summary: str
    approval_action: ApprovalAction
    approval_reviewer: str
    approval_note: str
    release_status: ReleaseStatus
    release_bulletin: str


# endregion lab14-schemas
