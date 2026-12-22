"""Lab 03 百工具 Ops 动态检索与模型智能路由 Agent 组装与执行入口。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import ToolSearchMiddleware
from langchain.agents.middleware.tool_search import ToolRetriever
from langchain_core.decisions import ChoiceAnswer
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool

from lab_03_dynamic_tools_routing.catalog import (
    build_ops_tool_catalog,
    estimate_tool_schema_tokens,
    filter_tools_for_role,
)
from lab_03_dynamic_tools_routing.middlewares import (
    OpsMetricsRecorder,
    RbacGuardMiddleware,
    build_metrics_probe,
    build_role_dynamic_prompt,
)
from lab_03_dynamic_tools_routing.retriever import build_tool_retriever
from lab_03_dynamic_tools_routing.router import build_model_router, describe_chat_model
from lab_03_dynamic_tools_routing.schemas import (
    OpsRoutingReport,
    OpsToolSpec,
    OpsUserContext,
    RetrieverKind,
    RoutingDecisionInfo,
    ToolLoadingMode,
)
from langchain_learning.models import get_chat_model


@dataclass(frozen=True)
class OpsAgentMeta:
    """编译后 Ops 路由 Agent 附带的强类型目录与模型档位元数据。"""

    all_tools: list[BaseTool]
    specs_by_name: dict[str, OpsToolSpec]
    route_models: dict[str, str]


# region build-agent
def build_ops_router_agent(
    *,
    fast_model: BaseChatModel | None = None,
    smart_model: BaseChatModel | None = None,
    classifier_model: BaseChatModel | None = None,
    retriever_kind: RetrieverKind = "bilingual-bm25",
    retriever: ToolRetriever | None = None,
    embeddings: Embeddings | None = None,
    loading: ToolLoadingMode = "bind",
    top_k: int = 5,
) -> tuple[Any, OpsMetricsRecorder, OpsAgentMeta]:
    """按外 → 内顺序组装智能路由、三层 RBAC 隔离与百工具动态检索 Agent。

    中间件编排顺序：
    1. `ModelRouterMiddleware`（置于最外层先决定 `fast`/`smart` 模型，满足官方要求）
    2. `@dynamic_prompt`（读取 `OpsUserContext` 注入角色权限策略）
    3. `RbacGuardMiddleware`（外层 `wrap_model_call` 剥离无权工具 + `wrap_tool_call` 硬鉴权）
    4. `ToolSearchMiddleware`（在当前角色已授权工具池中按需检索加载）
    5. `ops_binding_metrics_probe`（最内层统计每轮实际绑定工具数与 Schema Token 节省率）
    """
    fast_chat = fast_model or get_chat_model(tier="fast", thinking=False, temperature=0.0)
    smart_chat = smart_model or get_chat_model(tier="smart", thinking=False, temperature=0.0)
    classifier_chat = classifier_model or fast_chat

    all_tools, specs_by_name = build_ops_tool_catalog()
    full_tokens = estimate_tool_schema_tokens(all_tools)
    recorder = OpsMetricsRecorder(
        total_catalog_tools=len(all_tools),
        full_catalog_tokens=full_tokens,
    )

    active_retriever = retriever or build_tool_retriever(
        retriever_kind,
        k=top_k,
        embeddings=embeddings,
    )

    def _role_searchable_catalog(
        state: Any,  # noqa: ARG001 - SearchableToolsFn 签名
        runtime: Any,
    ) -> Sequence[BaseTool]:
        ctx: OpsUserContext = runtime.context
        return filter_tools_for_role(all_tools, specs_by_name, ctx.role)

    model_router = build_model_router(
        fast_model=fast_chat,
        smart_model=smart_chat,
        classifier_model=classifier_chat,
    )
    role_prompt_mw = build_role_dynamic_prompt(specs_by_name)
    rbac_guard_mw = RbacGuardMiddleware(specs_by_name=specs_by_name, recorder=recorder)
    tool_search_mw = ToolSearchMiddleware(
        retriever=active_retriever,
        searchable_tools=_role_searchable_catalog,
        loading=loading,
    )
    metrics_probe_mw = build_metrics_probe(recorder)

    agent = create_agent(
        model=fast_chat,
        tools=all_tools,
        context_schema=OpsUserContext,
        middleware=[
            model_router,
            role_prompt_mw,
            rbac_guard_mw,
            tool_search_mw,
            metrics_probe_mw,
        ],
        name="ops_dynamic_router_agent",
    )
    meta = OpsAgentMeta(
        all_tools=all_tools,
        specs_by_name=specs_by_name,
        route_models={
            "fast": describe_chat_model(fast_chat),
            "smart": describe_chat_model(smart_chat),
        },
    )
    return agent, recorder, meta


# endregion build-agent


# region run-ops-request
def run_ops_request(
    user_query: str,
    *,
    user_context: OpsUserContext,
    fast_model: BaseChatModel | None = None,
    smart_model: BaseChatModel | None = None,
    classifier_model: BaseChatModel | None = None,
    retriever_kind: RetrieverKind = "bilingual-bm25",
    retriever: ToolRetriever | None = None,
    embeddings: Embeddings | None = None,
    loading: ToolLoadingMode = "bind",
    top_k: int = 5,
) -> OpsRoutingReport:
    """运行百工具 Ops 智能路由 Agent 并返回含路由决策与 Token 节省率的可观测报告。"""
    agent, recorder, meta = build_ops_router_agent(
        fast_model=fast_model,
        smart_model=smart_model,
        classifier_model=classifier_model,
        retriever_kind=retriever_kind,
        retriever=retriever,
        embeddings=embeddings,
        loading=loading,
        top_k=top_k,
    )
    state = agent.invoke(
        {"messages": [{"role": "user", "content": user_query}]},
        context=user_context,
    )

    route_answer = state.get("model_route")
    routing_info: RoutingDecisionInfo | None = None
    if isinstance(route_answer, ChoiceAnswer):
        resolved_model = meta.route_models.get(route_answer.choice, route_answer.choice)
        routing_info = RoutingDecisionInfo(
            selected_route=route_answer.choice,
            confidence=route_answer.confidence,
            probabilities=dict(route_answer.probabilities),
            resolved_model=resolved_model,
        )

    messages = list(state.get("messages") or [])
    ai_messages = [m for m in messages if isinstance(m, AIMessage) and str(m.content).strip()]
    final_answer = str(ai_messages[-1].content) if ai_messages else ""
    permitted_count = len(
        filter_tools_for_role(meta.all_tools, meta.specs_by_name, user_context.role)
    )

    return recorder.to_report(
        query=user_query,
        user_context=user_context,
        retriever_kind=retriever_kind,
        loading_mode=loading,
        role_permitted_tools=permitted_count,
        routing=routing_info,
        final_answer=final_answer,
    )


# endregion run-ops-request
