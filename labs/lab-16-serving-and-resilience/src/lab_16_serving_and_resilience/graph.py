"""Lab 16 云原生服务排障多模式异步流式核心图与 `langgraph dev` 导出入口。

统一支持：
- `astream(..., stream_mode=["messages", "updates", "custom"])` 供 FastAPI 原生 SSE 网关实时桥接；
- 经 `langgraph.json` 导出 `make_langgraph_dev_graph` 供 `langgraph dev` 本地热重载调试；
- 接入公共底座模型工厂与检查点（Checkpointer），保持研发期与生产期完全共享同一核心图。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from lab_16_serving_and_resilience.schemas import ModelTier, ServingAgentState
from lab_16_serving_and_resilience.tools import build_serving_tools
from langchain_learning import Settings, get_chat_model

MAX_TOOL_ROUNDS = 3

_SYSTEM_PROMPT = (
    "你是云原生微服务 SRE 排障专家。请先调用可用的只读工具核查 Pod 健康、网关延迟或 Runbook，"
    "调用工具前不要输出冗余开场白；拿到证据后用精炼纯文本中文作答（控制在 130 字以内，"
    "不使用 Markdown 标题或分隔线），仅包含【根因定位】与【应急止血】两段。"
)


# region lab16-serving-graph
def _route_after_triage(state: ServingAgentState) -> Literal["tools", "finalize_answer"]:
    """若最新模型消息包含工具调用且未达循环上限则进入 ToolNode，否则收口输出。"""
    last_msg = state["messages"][-1]
    if getattr(last_msg, "tool_calls", None) and state.get("tool_rounds", 0) < MAX_TOOL_ROUNDS:
        return "tools"
    return "finalize_answer"


def _emit_triage_progress(service_name: str, round_idx: int) -> None:
    """通过 LangGraph 原生 custom 通道发射单调递增的排障阶段进度事件。"""
    writer = get_stream_writer()
    if round_idx == 0:
        writer(
            {
                "stage": "plan_diagnostics",
                "percent": 40,
                "detail": f"正在分析 {service_name} 告警并调度只读诊断工具",
            }
        )
    else:
        writer(
            {
                "stage": "synthesize_advice",
                "percent": 80,
                "detail": f"已采集 {service_name} 实时证据，正在流式生成根因定位与止血建议",
            }
        )


def build_serving_graph(
    *,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    settings: Settings | None = None,
) -> Any:
    """构建支持多模式异步流式与检查点持久化的云原生排障核心状态机。

    Args:
        model: 可选外部注入对话模型（离线单测可注入启用 `stream_chunk_size` 的
            `ScriptedToolChatModel`）。
        tier: 未注入 `model` 时从模型工厂获取的档位，默认 `fast`。
        checkpointer: 可选检查点实例（`langgraph dev` 托管持久化时传 `None`，
            FastAPI 生产网关传入由 `open_async_checkpointer` 托管的异步检查点）。
        settings: 可选环境配置快照。

    Returns:
        已编译的 LangGraph `CompiledStateGraph`。
    """
    tools = build_serving_tools()
    resolved_model = model or get_chat_model(tier=tier, thinking=False, settings=settings)
    bound_model = resolved_model.bind_tools(tools)

    def prepare_request(state: ServingAgentState) -> dict[str, Any]:
        """节点 1：规范化目标服务上下文并发射初始化进度。"""
        service = (state.get("service_name") or "order-gateway").strip()
        writer = get_stream_writer()
        writer(
            {
                "stage": "prepare_request",
                "percent": 15,
                "detail": f"已受理租户 {state.get('tenant_id', 'default')} 对 {service} 的排障请求",
            }
        )
        return {"service_name": service, "stage": "context_ready"}

    def _triage_sync(state: ServingAgentState) -> dict[str, Any]:
        """节点 2（同步路径）：推送阶段进度并同步调用模型。"""
        round_idx = int(state.get("tool_rounds", 0))
        _emit_triage_progress(state.get("service_name", "order-gateway"), round_idx)
        prompt_messages = [SystemMessage(content=_SYSTEM_PROMPT), *state["messages"]]
        reply = bound_model.invoke(prompt_messages)
        return {
            "messages": [reply],
            "tool_rounds": round_idx + 1,
            "stage": "tool_planned" if getattr(reply, "tool_calls", None) else "synthesized",
        }

    async def _triage_async(state: ServingAgentState) -> dict[str, Any]:
        """节点 2（原生异步路径）：配合 `astream` 直接流式产出 Token 增量。"""
        round_idx = int(state.get("tool_rounds", 0))
        _emit_triage_progress(state.get("service_name", "order-gateway"), round_idx)
        prompt_messages = [SystemMessage(content=_SYSTEM_PROMPT), *state["messages"]]
        reply = await bound_model.ainvoke(prompt_messages)
        return {
            "messages": [reply],
            "tool_rounds": round_idx + 1,
            "stage": "tool_planned" if getattr(reply, "tool_calls", None) else "synthesized",
        }

    def finalize_answer(state: ServingAgentState) -> dict[str, Any]:
        """节点 4：发射 100% 完成事件，标记整条排障流水线收口。"""
        writer = get_stream_writer()
        writer(
            {
                "stage": "completed",
                "percent": 100,
                "detail": f"{state.get('service_name', 'order-gateway')} 排障诊断已完成",
            }
        )
        return {"stage": "completed"}

    builder = StateGraph(ServingAgentState)
    builder.add_node("prepare_request", prepare_request)
    builder.add_node("triage_agent", RunnableLambda(_triage_sync, afunc=_triage_async))
    builder.add_node("tools", ToolNode(tools, handle_tool_errors=True))
    builder.add_node("finalize_answer", finalize_answer)

    builder.add_edge(START, "prepare_request")
    builder.add_edge("prepare_request", "triage_agent")
    builder.add_conditional_edges(
        "triage_agent",
        _route_after_triage,
        {"tools": "tools", "finalize_answer": "finalize_answer"},
    )
    builder.add_edge("tools", "triage_agent")
    builder.add_edge("finalize_answer", END)
    return builder.compile(checkpointer=checkpointer)


def make_langgraph_dev_graph() -> Any:
    """供 `langgraph.json` 与 `langgraph dev` 延迟装载的标准无参图工厂（不接管外部检查点）。"""
    return build_serving_graph(checkpointer=None)


# endregion lab16-serving-graph
