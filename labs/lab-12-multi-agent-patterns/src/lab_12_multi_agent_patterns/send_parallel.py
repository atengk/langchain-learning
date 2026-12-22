"""拓扑 3：Router + Send 动态并行扇出与 Reducer 汇聚。

前置路由节点按技术方案的 `risk_tags` 动态决定需要激活的专家子集，
经条件边返回 `[Send("expert_review", {...}), ...]` 并行扇出至共享工作节点，
各并行分支通过 `Annotated[list[...], operator.add]` Reducer 自动汇聚至终态裁决节点。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import operator
from collections.abc import Mapping
from typing import Annotated, Any, TypedDict

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from lab_12_multi_agent_patterns.experts import invoke_expert_assessment, resolve_expert_model
from lab_12_multi_agent_patterns.schemas import (
    ALL_EXPERT_ROLES,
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

_ROLE_TAG_RULES: dict[ExpertRole, frozenset[str]] = {
    "security": frozenset({"pii", "compliance", "auth", "encryption", "audit"}),
    "architecture": frozenset({"sharding", "async_bus", "ha", "outbox", "migration"}),
    "finops": frozenset({"budget", "capacity", "finops", "cost", "storage"}),
}


# region send-parallel-graph
class SendParallelState(TypedDict, total=False):
    """Router + Send 并行聚合主图状态。"""

    proposal: dict[str, Any]
    selected_experts: list[ExpertRole]
    assessments: Annotated[list[dict[str, Any]], operator.add]
    route_trace: Annotated[list[str], operator.add]
    verdict: dict[str, Any] | None


class ExpertWorkerInput(TypedDict):
    """单个 `Send` 并行工作分支接收的隔离载荷。"""

    proposal: dict[str, Any]
    expert: ExpertRole


def select_experts_by_risk_tags(risk_tags: list[str]) -> list[ExpertRole]:
    """根据技术方案风险标签动态筛选待激活的专家子集（无匹配时保底全选）。"""
    normalized = {tag.strip().lower() for tag in risk_tags if tag.strip()}
    selected: list[ExpertRole] = [
        role for role in ALL_EXPERT_ROLES if normalized & _ROLE_TAG_RULES[role]
    ]
    return selected if selected else list(ALL_EXPERT_ROLES)


def build_send_parallel_graph(
    *,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建 Router + `Send` 动态并行扇出与 Reducer 汇聚 `StateGraph`。"""
    cfg = settings or get_settings()
    model_cache: dict[ExpertRole, BaseChatModel] = {}

    def _get_role_model(role: ExpertRole) -> BaseChatModel:
        """按需懒解析专家模型，确保被路由裁剪跳过的专家绝不触发模型工厂初始化。"""
        if role not in model_cache:
            model_cache[role] = resolve_expert_model(
                role,
                model=model,
                expert_models=expert_models,
                tier=tier,
                settings=cfg,
            )
        return model_cache[role]

    def route_reviewers(state: SendParallelState) -> dict[str, Any]:
        proposal = ProposalBrief.model_validate(state["proposal"])
        selected = select_experts_by_risk_tags(proposal.risk_tags)
        return {
            "selected_experts": selected,
            "route_trace": [f"router -> fanout({len(selected)}): {', '.join(selected)}"],
        }

    def dispatch_experts(state: SendParallelState) -> list[Send]:
        selected = state.get("selected_experts") or list(ALL_EXPERT_ROLES)
        return [
            Send(
                "expert_review",
                {
                    "proposal": state["proposal"],
                    "expert": role,
                },
            )
            for role in selected
        ]

    def expert_review(worker_state: ExpertWorkerInput) -> dict[str, Any]:
        role: ExpertRole = worker_state["expert"]
        proposal = ProposalBrief.model_validate(worker_state["proposal"])
        assessment = invoke_expert_assessment(
            role,
            proposal,
            model=_get_role_model(role),
        )
        return {
            "assessments": [assessment.model_dump()],
            "route_trace": [
                f"send[{role}] -> score={assessment.score}, risk={assessment.risk_level}"
            ],
        }

    def synthesize_verdict(state: SendParallelState) -> dict[str, Any]:
        parsed = [ExpertAssessment.model_validate(item) for item in state.get("assessments", [])]
        # 按固定角色顺序稳定排序，消除并发线程完成次序带来的输出抖动
        order = {role: idx for idx, role in enumerate(ALL_EXPERT_ROLES)}
        parsed.sort(key=lambda item: order[item.expert])

        selected = state.get("selected_experts") or list(ALL_EXPERT_ROLES)
        trace = list(state.get("route_trace", []))
        metrics = TopologyMetrics(
            control_flow="Router 筛选 + Send 并行扇出 + Reducer 聚合",
            model_calls=len(parsed),
            parallel_branches=max(1, len(selected)),
            private_state_isolated=True,
            private_keys_leaked=[],
        )
        verdict = synthesize_verdict_from_assessments(
            topology="send",
            assessments=parsed,
            trace=trace,
            metrics=metrics,
            summary=(
                f"Router 按风险标签动态扇出 {len(selected)} 条并行专家分支"
                f"（{', '.join(selected)}），经 operator.add Reducer 聚合收敛最终裁决。"
            ),
        )
        return {"verdict": verdict.model_dump()}

    builder = StateGraph(SendParallelState)
    builder.add_node("route_reviewers", route_reviewers)
    builder.add_node("expert_review", expert_review)
    builder.add_node("synthesize_verdict", synthesize_verdict)

    builder.add_edge(START, "route_reviewers")
    builder.add_conditional_edges("route_reviewers", dispatch_experts, ["expert_review"])
    builder.add_edge("expert_review", "synthesize_verdict")
    builder.add_edge("synthesize_verdict", END)

    return builder.compile()


# endregion send-parallel-graph


def run_send_parallel_review(
    *,
    proposal: ProposalBrief | None = None,
    expert_models: Mapping[ExpertRole, BaseChatModel] | None = None,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> ReviewVerdict:
    """运行 Router + `Send` 动态并行聚合拓扑并返回统一 `ReviewVerdict`。"""
    active_proposal = proposal or default_order_migration_proposal()
    graph = build_send_parallel_graph(
        expert_models=expert_models,
        model=model,
        tier=tier,
        settings=settings,
    )
    final_state = graph.invoke(
        {
            "proposal": active_proposal.model_dump(),
            "assessments": [],
            "route_trace": [],
        }
    )
    return ReviewVerdict.model_validate(final_state["verdict"])
