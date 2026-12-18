"""Lab 01 强契约输入/输出数据模型定义。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# region triage-schema
class TicketTriageResult(BaseModel):
    """工单智能分诊强类型结构化输出契约。"""

    ticket_id: str = Field(
        description="已核实的规范工单编号（如 INC-2026-0842），无法定位时填 UNKNOWN"
    )
    service_name: str = Field(description="受影响的核心微服务名称，无法确认时填 unknown")
    severity: Literal["P0", "P1", "P2", "P3"] = Field(
        description="依据影响面与 SLA 判定的故障严重级别"
    )
    category: str = Field(
        description="标准故障分类标签，如 database/connection-pool、release/regression"
    )
    root_cause_summary: str = Field(
        description="基于工具返回证据归纳的根因摘要（严禁编造未查证事实）"
    )
    recommended_action: str = Field(description="明确可执行的下一步处置动作或降级建议")
    owner_team: str = Field(description="对应值班负责人或责任团队名称")
    requires_human_approval: bool = Field(
        description="若涉及回滚、限流变更或重启等生产写操作则为 True，纯观测/补信息为 False"
    )
    evidence_sources: list[str] = Field(
        default_factory=list,
        description="支撑本次判断的工具证据来源列表，例如 lookup_ticket(INC-2026-0842)",
    )


# endregion triage-schema


# region lcel-schema
class AlertQuickTag(BaseModel):
    """无工具单步告警快筛结构（用于对比 LCEL 轻量原语定位）。"""

    service_hint: str = Field(description="从告警文本中提取的疑似服务名")
    urgency: Literal["high", "medium", "low"] = Field(description="初步紧急度判定")
    summary: str = Field(description="不超过 30 字的一句话告警摘要")


# endregion lcel-schema
