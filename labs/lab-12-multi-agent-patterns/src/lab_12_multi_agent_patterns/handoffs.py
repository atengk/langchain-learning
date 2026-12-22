"""拓扑 2：Handoffs（控制权移交，去中心化接力 + max_handoffs 熔断）。

在父 `StateGraph` 内由 3 个 `create_agent` 专家节点组成去中心化接力网络：
- 每位专家通过注入 `runtime: ToolRuntime` 的交接工具返回
  `Command(goto=..., graph=Command.PARENT, update=...)`，直接把执行主导权移交给下一位专家，
  无需每轮回退中央编排器（严禁引入已淘汰的 `langgraph-supervisor`）；
- 共享状态维护 `handoff_count` 与 `max_handoffs`（默认 4），防止专家间循环互踢引发死循环。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import operator
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from langchain.agents import AgentState, create_agent
from langchain.tools import ToolRuntime
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from lab_12_multi_agent_patterns.experts import resolve_expert_model
from lab_12_multi_agent_patterns.schemas import (
    EXPERT_ROLE_LABELS,
    ExpertAssessment,
    ExpertRole,
    ModelTier,
    ProposalBrief,
    ReviewVerdict,
    RiskLevel,
    TopologyMetrics,
    default_order_migration_proposal,
    synthesize_verdict_from_assessments,
)
from langchain_learning.config import Settings, get_settings


# region handoffs-graph
class HandoffGraphState(AgentState):
    """控制权移交（Handoff）父图与各专家子节点共享的强类型状态。"""

    proposal: dict[str, Any]
    active_agent: str
    assessments: Annotated[list[dict[str, Any]], operator.add]
    handoff_log: Annotated[list[str], operator.add]
    handoff_count: int
    max_handoffs: int
    fuse_triggered: bool
    verdict: dict[str, Any] | None


def _build_assessment(
    role: ExpertRole,
    score: int,
    risk_level: RiskLevel,
    findings: list[str],
    recommendations: list[str],
    default_finding: str,
    default_recommendation: str,
) -> ExpertAssessment:
    """将模型工具入参钳位至合法评分范围（0-100）并构造强类型评估对象。"""
    clamped_score = max(0, min(100, int(score)))
    return ExpertAssessment(
        expert=role,
        score=clamped_score,
        risk_level=risk_level,
        findings=findings or [default_finding],
        recommendations=recommendations or [default_recommendation],
    )


def _synthesize_handoff_verdict(state: Mapping[str, Any]) -> ReviewVerdict:
    """统一汇总 Handoffs 父图终态裁决，供 `finalize_handoff` 与自然结束兜底复用。"""
    raw_assessments = list(state.get("assessments", []))
    parsed = [ExpertAssessment.model_validate(item) for item in raw_assessments]
    handoff_log = list(state.get("handoff_log", []))
    ai_turns = sum(1 for msg in state.get("messages", []) if isinstance(msg, AIMessage))
    # Command.PARENT 直接跳出 create_agent 子图时，子图内刚发出的 AIMessage 不会合并进父图，
    # 因此模型调用次数至少等于已提交的专家评估数。
    model_calls = max(ai_turns, len(parsed))
    fuse_flag = bool(state.get("fuse_triggered", False))
    outcome_label = "触发 max_handoffs 熔断后收口" if fuse_flag else "完成全链路接力"
    summary = (
        f"控制权移交（Handoff）{outcome_label}，"
        f"历经 {len(handoff_log)} 步移交，收敛 {len(parsed)} 份专家评估。"
    )
    metrics = TopologyMetrics(
        control_flow="专家去中心化接力（Command.PARENT）",
        model_calls=model_calls,
        parallel_branches=1,
        private_state_isolated=False,
        private_keys_leaked=[],
    )
    return synthesize_verdict_from_assessments(
        topology="handoffs",
        assessments=parsed,
        trace=handoff_log,
        metrics=metrics,
        summary=summary,
    )


def _build_expert_handoff_tools(
    current_role: ExpertRole,
    *,
    default_max_handoffs: int = 4,
) -> list[BaseTool]:
    """为指定专家构造带 `ToolRuntime` 的控制权移交与收口工具。"""

    @tool
    def handoff_to_expert(
        target_expert: ExpertRole,
        score: int,
        risk_level: RiskLevel,
        findings: list[str],
        recommendations: list[str],
        reason: str,
        runtime: ToolRuntime,
    ) -> Command[
        Literal["security_agent", "architecture_agent", "finops_agent", "finalize_handoff"]
    ]:
        """提交当前专家评估（score 0-100）并移交控制权；触达上限或自环时自动收敛。"""
        assessment = _build_assessment(
            current_role,
            score,
            risk_level,
            findings,
            recommendations,
            "已核查核心风险项",
            "按标准基线整改",
        )
        current_count = int(runtime.state.get("handoff_count", 0))
        limit = int(runtime.state.get("max_handoffs", default_max_handoffs))

        if current_count >= limit:
            fuse_entry = f"{current_role}->FUSE(max_handoffs={limit})"
            return Command(
                goto="finalize_handoff",
                graph=Command.PARENT,
                update={
                    "messages": [
                        ToolMessage(
                            content=f"已达 max_handoffs={limit} 熔断上限，结束接力并汇总。",
                            tool_call_id=runtime.tool_call_id,
                        )
                    ],
                    "active_agent": "finalize_handoff",
                    "assessments": [assessment.model_dump()],
                    "handoff_log": [fuse_entry],
                    "fuse_triggered": True,
                },
            )

        if target_expert == current_role:
            return Command(
                goto="finalize_handoff",
                graph=Command.PARENT,
                update={
                    "messages": [
                        ToolMessage(
                            content=(
                                f"检测到 {current_role} 自环移交，已自动收敛至 finalize_handoff。"
                            ),
                            tool_call_id=runtime.tool_call_id,
                        )
                    ],
                    "active_agent": "finalize_handoff",
                    "assessments": [assessment.model_dump()],
                    "handoff_log": [f"{current_role}->finalize_handoff"],
                },
            )

        target_node = f"{target_expert}_agent"
        log_entry = f"{current_role}->{target_expert}: {reason}"
        return Command(
            goto=target_node,
            graph=Command.PARENT,
            update={
                "messages": [
                    ToolMessage(
                        content=(
                            f"【{EXPERT_ROLE_LABELS[current_role]}】已提交评估"
                            f"（score={assessment.score}, risk={assessment.risk_level}），"
                            f"并将控制权移交至 {target_node}，移交线索：{reason}"
                        ),
                        tool_call_id=runtime.tool_call_id,
                    )
                ],
                "active_agent": target_node,
                "assessments": [assessment.model_dump()],
                "handoff_log": [log_entry],
                "handoff_count": current_count + 1,
            },
        )

    @tool
    def complete_handoff_review(
        score: int,
        risk_level: RiskLevel,
        findings: list[str],
        recommendations: list[str],
        runtime: ToolRuntime,
    ) -> Command[Literal["finalize_handoff"]]:
        """提交当前专家评估（score 0-100）并结束去中心化接力，转入终态裁决节点。"""
        assessment = _build_assessment(
            current_role,
            score,
            risk_level,
            findings,
            recommendations,
            "已完成最终维度核查",
            "保持周期性巡检",
        )
        return Command(
            goto="finalize_handoff",
            graph=Command.PARENT,
            update={
                "messages": [
                    ToolMessage(
                        content=(
                            f"【{EXPERT_ROLE_LABELS[current_role]}】已完成末环评估"
                            f"（score={assessment.score}, risk={assessment.risk_level}），"
                            "转入终态裁决。"
                        ),
                        tool_call_id=runtime.tool_call_id,
                    )
                ],
                "active_agent": "finalize_handoff",
                "assessments": [assessment.model_dump()],
                "handoff_log": [f"{current_role}->finalize_handoff"],
            },
        )

    return [handoff_to_expert, complete_handoff_review]


_HANDOFF_ROLE_PROMPTS: dict[ExpertRole, str] = {
    "security": (
        "你是【安全合规专家（security）】。你处于去中心化评审链第 1 环。"
        "请核查方案的 PII 脱敏、跨区同步与审计日志风险，然后必须调用 "
        "`handoff_to_expert(target_expert='architecture', ...)` 将控制权移交给架构专家。"
        "严禁不调用工具直接结束。"
    ),
    "architecture": (
        "你是【高可用架构专家（architecture）】。请结合前序安全合规线索，核查分库键热点、"
        "双写一致性与 Outbox 幂等风险，然后必须调用 "
        "`handoff_to_expert(target_expert='finops', ...)` 将控制权移交给 FinOps 专家。"
        "严禁不调用工具直接结束。"
    ),
    "finops": (
        "你是【成本与容量专家（finops）】。你处于去中心化评审链末环，请结合前序安全与架构线索，"
        "核查双写过渡期预算与冷归档降本空间，然后必须调用 `complete_handoff_review(...)` "
        "提交评估并结束评审。严禁不调用工具直接结束。"
    ),
}


def build_handoffs_graph(
    *,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    model: BaseChatModel | None = None,
    max_handoffs: int = 4,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建基于 `Command(goto=..., graph=Command.PARENT)` 的去中心化控制权移交父图。"""
    cfg = settings or get_settings()

    expert_agents: dict[ExpertRole, CompiledStateGraph[Any, Any, Any, Any]] = {}
    for role in ("security", "architecture", "finops"):
        role_model = resolve_expert_model(
            role,
            model=model,
            expert_models=expert_models,
            tier=tier,
            settings=cfg,
        )
        expert_agents[role] = create_agent(
            model=role_model,
            tools=_build_expert_handoff_tools(role, default_max_handoffs=max_handoffs),
            system_prompt=_HANDOFF_ROLE_PROMPTS[role],
            state_schema=HandoffGraphState,
            name=f"{role}_agent",
        )

    def finalize_handoff(state: HandoffGraphState) -> dict[str, Any]:
        verdict = _synthesize_handoff_verdict(state)
        return {
            "active_agent": "finalize_handoff",
            "verdict": verdict.model_dump(),
        }

    builder = StateGraph(HandoffGraphState)
    builder.add_node(
        "security_agent",
        expert_agents["security"],
        destinations=("architecture_agent", "finops_agent", "finalize_handoff"),
    )
    builder.add_node(
        "architecture_agent",
        expert_agents["architecture"],
        destinations=("security_agent", "finops_agent", "finalize_handoff"),
    )
    builder.add_node(
        "finops_agent",
        expert_agents["finops"],
        destinations=("security_agent", "architecture_agent", "finalize_handoff"),
    )
    builder.add_node("finalize_handoff", finalize_handoff)

    # 仅保留入口与终态边；专家节点完全由 Command(goto=..., graph=Command.PARENT) 驱动跳转。
    # 严禁为发出 Command.PARENT 的节点叠加静态 add_edge，以免静态边与动态跳转并行引发写冲突。
    builder.add_edge(START, "security_agent")
    builder.add_edge("finalize_handoff", END)

    return builder.compile()


# endregion handoffs-graph


def run_handoffs_review(
    *,
    proposal: ProposalBrief | None = None,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    model: BaseChatModel | None = None,
    max_handoffs: int = 4,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> ReviewVerdict:
    """运行控制权移交（Handoff）拓扑并返回统一 `ReviewVerdict`。"""
    active_proposal = proposal or default_order_migration_proposal()
    graph = build_handoffs_graph(
        expert_models=expert_models,
        model=model,
        max_handoffs=max_handoffs,
        tier=tier,
        settings=settings,
    )
    user_brief = (
        f"请开展技术方案去中心化评审：{active_proposal.title}（{active_proposal.proposal_id}）。\n"
        f"背景摘要：{active_proposal.summary}\n"
        f"架构改动：{active_proposal.architecture_changes}\n"
        f"安全与合规面：{active_proposal.data_compliance_scope}\n"
        f"容量与预算：{active_proposal.capacity_budget}"
    )
    final_state = graph.invoke(
        {
            "messages": [{"role": "user", "content": user_brief}],
            "proposal": active_proposal.model_dump(),
            "active_agent": "security_agent",
            "assessments": [],
            "handoff_log": [],
            "handoff_count": 0,
            "max_handoffs": max_handoffs,
            "fuse_triggered": False,
        }
    )
    if final_state.get("verdict") is not None:
        return ReviewVerdict.model_validate(final_state["verdict"])
    return _synthesize_handoff_verdict(final_state)
