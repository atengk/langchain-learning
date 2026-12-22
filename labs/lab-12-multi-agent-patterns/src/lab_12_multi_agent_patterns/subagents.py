"""拓扑 1：Subagents-as-Tools（中心化编排与上下文隔离）。

中央 Supervisor `create_agent` 将 3 位专家封装为强类型 `@tool`：
- Supervisor 仅下发精简子任务（`focus`），无需把各专家的内部推演上下文暴露给彼此；
- 每个专家工具独立执行结构化评估，仅将精简结构化摘要回传给 Supervisor 收敛最终意见。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph.state import CompiledStateGraph

from lab_12_multi_agent_patterns.experts import invoke_expert_assessment, resolve_expert_model
from lab_12_multi_agent_patterns.schemas import (
    ExpertAssessment,
    ExpertRole,
    ModelTier,
    ProposalBrief,
    ReviewVerdict,
    TopologyMetrics,
    default_order_migration_proposal,
    synthesize_verdict_from_assessments,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.models import get_chat_model

_SUPERVISOR_SYSTEM_PROMPT = (
    "你是技术方案评审委员会主控编排官（Supervisor）。"
    "收到技术方案评审请求后，必须依次或并行调用以下 3 位专家工具获取独立评审摘要："
    "1) review_security_compliance（安全合规）"
    "2) review_architecture_resilience（高可用架构）"
    "3) review_finops_capacity（成本与容量）。"
    "每次调用仅传递聚焦该领域的精简核查任务（focus）。拿到全部 3 位专家摘要后，"
    "用 1-2 句简洁中文给出综合评审总结与整改前置条件。"
)


# region subagents-as-tools
def build_subagents_tool_reviewer(
    *,
    proposal: ProposalBrief | None = None,
    supervisor_model: BaseChatModel | None = None,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建 Subagents-as-Tools 中心化评审 Agent（严禁依赖 `langgraph-supervisor`）。"""
    cfg = settings or get_settings()
    active_proposal = proposal or default_order_migration_proposal()
    sup_llm = supervisor_model or model or get_chat_model(tier=tier, settings=cfg)

    sec_llm = resolve_expert_model(
        "security",
        model=model,
        expert_models=expert_models,
        tier=tier,
        settings=cfg,
    )
    arch_llm = resolve_expert_model(
        "architecture",
        model=model,
        expert_models=expert_models,
        tier=tier,
        settings=cfg,
    )
    finops_llm = resolve_expert_model(
        "finops",
        model=model,
        expert_models=expert_models,
        tier=tier,
        settings=cfg,
    )

    @tool
    def review_security_compliance(focus: str) -> str:
        """委派安全合规子专家核查 PII 脱敏、数据边界与审计日志，返回精简 JSON 摘要。"""
        assessment = invoke_expert_assessment(
            "security",
            active_proposal,
            model=sec_llm,
            focus=focus,
        )
        return assessment.model_dump_json()

    @tool
    def review_architecture_resilience(focus: str) -> str:
        """委派高可用架构子专家核查分库热点、双写一致性与消息幂等，返回精简 JSON 摘要。"""
        assessment = invoke_expert_assessment(
            "architecture",
            active_proposal,
            model=arch_llm,
            focus=focus,
        )
        return assessment.model_dump_json()

    @tool
    def review_finops_capacity(focus: str) -> str:
        """委派 FinOps 成本容量子专家核查过渡期预算与资源归档策略，返回精简 JSON 摘要。"""
        assessment = invoke_expert_assessment(
            "finops",
            active_proposal,
            model=finops_llm,
            focus=focus,
        )
        return assessment.model_dump_json()

    return create_agent(
        model=sup_llm,
        tools=[
            review_security_compliance,
            review_architecture_resilience,
            review_finops_capacity,
        ],
        system_prompt=_SUPERVISOR_SYSTEM_PROMPT,
        name="subagents_supervisor",
    )


# endregion subagents-as-tools


def run_subagents_review(
    *,
    proposal: ProposalBrief | None = None,
    supervisor_model: BaseChatModel | None = None,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> ReviewVerdict:
    """运行 Subagents-as-Tools 拓扑并从工具摘要与主控回复收敛 `ReviewVerdict`。"""
    active_proposal = proposal or default_order_migration_proposal()
    agent = build_subagents_tool_reviewer(
        proposal=active_proposal,
        supervisor_model=supervisor_model,
        expert_models=expert_models,
        model=model,
        tier=tier,
        settings=settings,
    )
    prompt = (
        f"请评审技术方案《{active_proposal.title}》（{active_proposal.proposal_id}）。\n"
        f"方案概述：{active_proposal.summary}\n"
        "请调用全部 3 位专家工具并输出综合结论。"
    )
    result = agent.invoke({"messages": [{"role": "user", "content": prompt}]})
    messages = list(result.get("messages", []))

    assessments_by_role: dict[ExpertRole, ExpertAssessment] = {}
    tool_invocations = 0
    trace: list[str] = []
    supervisor_turns = 0
    for msg in messages:
        if isinstance(msg, AIMessage):
            supervisor_turns += 1
        elif isinstance(msg, ToolMessage):
            raw_text = str(msg.content).strip()
            try:
                parsed = ExpertAssessment.model_validate(json.loads(raw_text))
                tool_invocations += 1
                assessments_by_role[parsed.expert] = parsed
                trace.append(f"tool[{parsed.expert}] -> {parsed.score}/{parsed.risk_level}")
            except (ValueError, TypeError):
                trace.append(f"supervisor -> {msg.name or 'tool'} (non-json)")

    assessments = list(assessments_by_role.values())
    final_summary = str(messages[-1].content).strip() if messages else ""
    metrics = TopologyMetrics(
        control_flow="Supervisor 中心委派（@tool 摘要回传）",
        model_calls=supervisor_turns + tool_invocations,
        parallel_branches=1,
        private_state_isolated=True,
        private_keys_leaked=[],
    )
    return synthesize_verdict_from_assessments(
        topology="subagents",
        assessments=assessments,
        trace=trace,
        metrics=metrics,
        summary=final_summary,
    )
