"""多专家共享提示词与结构化单专家评估辅助函数。

将 3 位固定专家（`security`、`architecture`、`finops`）的领域审查口径与模型解析
收束在单一模块，供四大拓扑按需复用，消除重复提示词与模型初始化样板代码。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from collections.abc import Mapping

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from lab_12_multi_agent_patterns.schemas import (
    EXPERT_ROLE_LABELS,
    ExpertAssessment,
    ExpertRole,
    ModelTier,
    ProposalBrief,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.models import get_chat_model

_EXPERT_SYSTEM_PROMPTS: dict[ExpertRole, str] = {
    "security": (
        "你是企业安全与数据合规首席评审专家（expert='security'）。"
        "请聚焦 PII 字段脱敏/加密、跨区同步合规、审计日志留存与权限最小化，"
        "输出结构化 ExpertAssessment，findings 与 recommendations 各给 1-2 条精炼中文要点。"
    ),
    "architecture": (
        "你是分布式高可用架构首席评审专家（expert='architecture'）。"
        "请聚焦分库键热点、双写一致性、异步事件总线 Outbox 幂等消费与故障回滚边界，"
        "输出结构化 ExpertAssessment，findings 与 recommendations 各给 1-2 条精炼中文要点。"
    ),
    "finops": (
        "你是云成本与容量规划首席评审专家（expert='finops'）。"
        "请聚焦双写过渡期资源叠加成本、峰值容量冗余与冷热数据归档降本路径，"
        "输出结构化 ExpertAssessment，findings 与 recommendations 各给 1-2 条精炼中文要点。"
    ),
}


def resolve_expert_model(
    role: ExpertRole,
    *,
    model: BaseChatModel | None = None,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> BaseChatModel:
    """按优先级解析指定专家使用的对话模型（角色注入 > 共享注入 > 模型工厂）。"""
    if expert_models is not None and role in expert_models:
        return expert_models[role]
    if model is not None:
        return model
    cfg = settings or get_settings()
    return get_chat_model(tier=tier, settings=cfg)


def build_proposal_context(proposal: ProposalBrief, role: ExpertRole) -> str:
    """按专家职责裁剪方案上下文字段，减少无关噪声注入。"""
    sections = [
        f"方案编号：{proposal.proposal_id}",
        f"方案标题：{proposal.title}",
        f"背景摘要：{proposal.summary}",
    ]
    if role == "security":
        sections.append(f"安全与合规面：{proposal.data_compliance_scope}")
    elif role == "architecture":
        sections.append(f"架构与总线改动：{proposal.architecture_changes}")
    else:
        sections.append(f"容量与预算明细：{proposal.capacity_budget}")
    if proposal.risk_tags:
        sections.append(f"风险标签：{', '.join(proposal.risk_tags)}")
    return "\n".join(sections)


def invoke_expert_assessment(
    role: ExpertRole,
    proposal: ProposalBrief,
    *,
    model: BaseChatModel,
    focus: str = "",
    extra_context: str = "",
) -> ExpertAssessment:
    """调用指定专家模型产出强类型 `ExpertAssessment`，并锁定 `expert` 角色标识。"""
    structured_llm = model.with_structured_output(ExpertAssessment)
    lines = [
        f"请以【{EXPERT_ROLE_LABELS[role]}】身份评审以下技术方案：",
        build_proposal_context(proposal, role),
    ]
    if focus.strip():
        lines.append(f"本次重点核查任务：{focus.strip()}")
    if extra_context.strip():
        lines.append(f"前置检查草稿线索：\n{extra_context.strip()}")

    raw = structured_llm.invoke(
        [
            SystemMessage(content=_EXPERT_SYSTEM_PROMPTS[role]),
            HumanMessage(content="\n".join(lines)),
        ]
    )
    assessment = raw if isinstance(raw, ExpertAssessment) else ExpertAssessment.model_validate(raw)
    if assessment.expert != role:
        return assessment.model_copy(update={"expert": role})
    return assessment
