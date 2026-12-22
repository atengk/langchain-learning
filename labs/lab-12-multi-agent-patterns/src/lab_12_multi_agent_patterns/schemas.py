"""Lab 12 共享技术方案评审领域契约、统一终态模型与对比报告结构。

四种官方多智能体协作拓扑（`subagents`、`handoffs`、`send`、`subgraphs`）
共用同一份工程技术方案输入（`ProposalBrief`）、3 位固定专家角色（`security`、
`architecture`、`finops`）与统一强类型评审裁决（`ReviewVerdict`），确保横向对比公平可复现。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ModelTier = Literal["fast", "smart"]
ExpertRole = Literal["security", "architecture", "finops"]
RiskLevel = Literal["low", "medium", "high"]
ReviewDecision = Literal["approve", "approve_with_conditions", "reject"]
TopologyName = Literal["subagents", "handoffs", "send", "subgraphs"]
TopologyChoice = Literal["all", "subagents", "handoffs", "send", "subgraphs"]

ALL_EXPERT_ROLES: tuple[ExpertRole, ...] = ("security", "architecture", "finops")
EXPERT_ROLE_LABELS: dict[ExpertRole, str] = {
    "security": "安全合规专家",
    "architecture": "高可用架构专家",
    "finops": "成本与容量专家",
}


# region multi-agent-schemas
class ProposalBrief(BaseModel):
    """待多专家评审的工程技术方案草案。"""

    proposal_id: str = Field(min_length=3, description="技术方案编号")
    title: str = Field(min_length=4, description="技术方案标题")
    summary: str = Field(min_length=10, description="核心背景与迁移目标")
    architecture_changes: str = Field(min_length=10, description="架构拆库与事件总线改动说明")
    data_compliance_scope: str = Field(min_length=10, description="敏感字段、脱敏与合规审计面")
    capacity_budget: str = Field(min_length=10, description="峰值 QPS、双写窗口与资源预算")
    risk_tags: list[str] = Field(
        default_factory=list,
        description="驱动 Router + Send 动态筛选专家的风险标签集合",
    )


class ExpertAssessment(BaseModel):
    """单个领域专家对技术方案的结构化评审结论。"""

    expert: ExpertRole = Field(description="评审专家角色标识")
    score: int = Field(ge=0, le=100, description="维度评分（0-100）")
    risk_level: RiskLevel = Field(description="该维度的风险等级：low / medium / high")
    findings: list[str] = Field(min_length=1, description="识别出的关键工程风险或发现")
    recommendations: list[str] = Field(min_length=1, description="可执行整改建议")


class TopologyMetrics(BaseModel):
    """用于横向对照四种协作拓扑的可量化运行指标。"""

    control_flow: str = Field(description="控制权流向描述")
    model_calls: int = Field(ge=0, description="本次运行累计模型调用次数")
    parallel_branches: int = Field(ge=1, description="最大并发专家分支数")
    private_state_isolated: bool = Field(description="是否严格隔离专家中间私有状态")
    private_keys_leaked: list[str] = Field(
        default_factory=list,
        description="检出泄漏至父图终态的私有键列表（正常应为空）",
    )


class ReviewVerdict(BaseModel):
    """四种协作拓扑统一收敛的最终技术评审裁决。"""

    topology: TopologyName = Field(description="产出该裁决的协作拓扑")
    decision: ReviewDecision = Field(description="综合放行裁决")
    overall_score: int = Field(ge=0, le=100, description="多专家加权/均值总分")
    assessments: list[ExpertAssessment] = Field(
        default_factory=list,
        description="各专家结构化评审清单",
    )
    handoff_or_route_trace: list[str] = Field(
        default_factory=list,
        description="路由、工具委派、控制权移交或子图投影审计轨迹",
    )
    metrics: TopologyMetrics = Field(description="拓扑可观测对比指标")
    summary: str = Field(min_length=4, description="面向评审委员会的简洁中文总结")


# endregion multi-agent-schemas


class TopologyComparisonReport(BaseModel):
    """同一技术方案在多套协作拓扑下的横向对比报告。"""

    proposal: ProposalBrief
    verdicts: list[ReviewVerdict]


def default_order_migration_proposal() -> ProposalBrief:
    """构造自包含的默认评审方案：《订单服务拆库与异步事件总线迁移方案》。"""
    return ProposalBrief(
        proposal_id="RFC-2026-ORDER-012",
        title="订单服务拆库与异步事件总线迁移方案",
        summary=(
            "将单体订单库按业务拆分为 16 分片集群，并把支付回调、库存扣减与风控通知"
            "从同步 RPC 迁移至基于 Outbox 的异步事件总线，支撑大促 18,000 TPS 峰值写入。"
        ),
        architecture_changes=(
            "前期按 user_id 哈希路由 16 分库；引入 Debezium CDC 双写校验 21 天，"
            "下游消费端需具备按 event_id 幂等去重与死信队列重放能力；"
            "头部大商户在峰值时段存在单分片写入热点风险。"
        ),
        data_compliance_scope=(
            "订单主表与同步事件载荷包含收货人手机号、详细地址与发票抬头等 PII 字段，"
            "跨可用区同步通道需开启字段级脱敏/加密与双写差异审计日志留存 180 天。"
        ),
        capacity_budget=(
            "双写过渡期 21 天内新旧 16 分片实例与事件总线集群叠加，月度基础设施增量预算 "
            "18%（约占季度预算红线 85%）；若过渡期压缩至 14 天并启用冷归档可降本 35%。"
        ),
        risk_tags=["pii", "compliance", "sharding", "async_bus", "budget", "capacity"],
    )


def synthesize_verdict_from_assessments(
    *,
    topology: TopologyName,
    assessments: list[ExpertAssessment],
    trace: list[str],
    metrics: TopologyMetrics,
    summary: str | None = None,
) -> ReviewVerdict:
    """按统一确定性规则将多专家评估收敛为标准 `ReviewVerdict`。"""
    if not assessments:
        return ReviewVerdict(
            topology=topology,
            decision="reject",
            overall_score=0,
            assessments=[],
            handoff_or_route_trace=list(trace),
            metrics=metrics,
            summary=summary or "未获得有效专家评估结果，默认拒绝放行。",
        )

    overall_score = round(sum(item.score for item in assessments) / len(assessments))
    risks = {item.risk_level for item in assessments}
    if "high" in risks or overall_score < 65:
        decision: ReviewDecision = "reject"
    elif "medium" in risks or overall_score < 85:
        decision = "approve_with_conditions"
    else:
        decision = "approve"

    auto_summary = summary
    if not auto_summary or not auto_summary.strip():
        roles_text = "、".join(EXPERT_ROLE_LABELS[item.expert] for item in assessments)
        auto_summary = (
            f"汇总 {roles_text} 共 {len(assessments)} 位专家评审（均分 {overall_score}），"
            f"最终裁决：{decision}。"
        )

    return ReviewVerdict(
        topology=topology,
        decision=decision,
        overall_score=overall_score,
        assessments=assessments,
        handoff_or_route_trace=list(trace),
        metrics=metrics,
        summary=auto_summary.strip(),
    )
