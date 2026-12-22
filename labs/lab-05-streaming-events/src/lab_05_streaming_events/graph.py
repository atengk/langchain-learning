"""Lab 05 四通道原生流式排障状态机与同步/异步流消费器。

统一通过 `stream_mode=["messages", "updates", "tools", "custom"]`（稳定 `v1` 元组协议）
将业务进度、工具增量输出/异常生命周期、图节点状态增量与模型逐 Token 报告拆流观测。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessageChunk, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableLambda
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from lab_05_streaming_events.schemas import (
    ChannelStats,
    DiagState,
    ScenarioName,
    StreamChannel,
    StreamDiagnosisReport,
    StreamEventRecord,
)
from lab_05_streaming_events.tools import build_diag_tools
from langchain_learning.config import Settings
from langchain_learning.models import get_chat_model

ModelTier = Literal["fast", "smart"]
STREAM_MODES: list[StreamChannel] = ["messages", "updates", "tools", "custom"]

SCENARIO_PROMPTS: dict[ScenarioName, tuple[str, str]] = {
    "incident": (
        "checkout-api",
        "生产告警：checkout-api 过去 5 分钟 P99 延迟飙升至 4820ms，"
        "请依次调用日志扫描、慢查询与连接池指标工具定位根因并给出立即止血方案。",
    ),
    "tool-error": (
        "checkout-api",
        "生产告警：checkout-api 延迟飙升，请调用日志扫描与连接池指标工具排查；"
        "若监控指标工具报错超时，请基于已获得的日志证据给出降级根因分析与止血建议。",
    ),
}

_SYSTEM_PROMPT = (
    "你是资深 SRE 故障排障专家。请先直接调用可用排障工具收集证据，调用工具前不要输出任何过渡文字；"
    "若某个监控工具返回超时或错误，请在最终结论中说明降级原因并结合其余健康工具证据定性。"
    "最终答复严格使用纯文本简洁中文（不超过 120 字，不使用 Markdown 标题、加粗或分隔线），"
    "仅包含【根因定位】与【应急止血】两段。"
)


# region build-graph
def _route_after_diagnose(state: DiagState) -> Literal["tools", "finalize_report"]:
    """若最新模型消息包含工具调用则路由至 ToolNode，否则进入终态收口节点。"""
    last_msg = state["messages"][-1]
    if getattr(last_msg, "tool_calls", None):
        return "tools"
    return "finalize_report"


def _emit_diagnose_progress(round_idx: int) -> None:
    """按推理轮次发射单调递增的业务阶段进度事件，避免多轮工具调用重复上报同一百分比。"""
    writer = get_stream_writer()
    if round_idx == 0:
        writer(
            {
                "stage": "plan_tools",
                "percent": 40,
                "detail": "正在研判告警并编排日志/慢查询/指标工具调用",
            }
        )
    elif round_idx == 1:
        writer(
            {
                "stage": "evaluate_evidence",
                "percent": 65,
                "detail": "已汇总首轮工具证据，正在判定是否补查或生成根因报告",
            }
        )
    else:
        writer(
            {
                "stage": "synthesize_root_cause",
                "percent": 85,
                "detail": "多轮工具证据齐备，正在流式输出最终根因定位与止血报告",
            }
        )


def build_stream_diag_graph(
    model: BaseChatModel | None = None,
    *,
    fail_metrics: bool = False,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> Any:
    """构建支持四通道原生流式观测的实时日志排障状态机。

    Args:
        model: 可选外部注入对话模型（离线单测传启用 `stream_chunk_size` 的
            `ScriptedToolChatModel`）。
        fail_metrics: 是否令指标工具触发受控超时异常，用于演练 `tool-error` 事件流。
        tier: 未注入 `model` 时从模型工厂获取的档位，默认 `fast`。
        settings: 可选环境配置快照。

    Returns:
        已编译的 LangGraph `CompiledStateGraph`（同步走 `invoke`，异步走原生 `ainvoke`）。
    """
    tools = build_diag_tools(fail_metrics=fail_metrics)
    resolved_model = model or get_chat_model(tier=tier, settings=settings)
    bound_model = resolved_model.bind_tools(tools)

    def prepare_context(state: DiagState) -> dict[str, Any]:
        """节点 1：发射初始业务进度事件，标记排障上下文就绪。"""
        writer = get_stream_writer()
        writer(
            {
                "stage": "prepare_context",
                "percent": 15,
                "detail": f"锁定故障服务 {state['service_name']}，准备启动多源排障工具",
            }
        )
        return {"stage": "context_ready"}

    def _diagnose_sync(state: DiagState) -> dict[str, Any]:
        """节点 2（同步路径）：推送阶段进度并同步调用模型。"""
        round_idx = state["tool_rounds"]
        _emit_diagnose_progress(round_idx)
        prompt_messages = [SystemMessage(content=_SYSTEM_PROMPT), *state["messages"]]
        reply = bound_model.invoke(prompt_messages)
        return {
            "messages": [reply],
            "tool_rounds": round_idx + 1,
            "stage": "tool_planned" if getattr(reply, "tool_calls", None) else "synthesized",
        }

    async def _diagnose_async(state: DiagState) -> dict[str, Any]:
        """节点 2（原生异步路径）：在 `astream` 下直接 `await ainvoke` 避免线程池中转。"""
        round_idx = state["tool_rounds"]
        _emit_diagnose_progress(round_idx)
        prompt_messages = [SystemMessage(content=_SYSTEM_PROMPT), *state["messages"]]
        reply = await bound_model.ainvoke(prompt_messages)
        return {
            "messages": [reply],
            "tool_rounds": round_idx + 1,
            "stage": "tool_planned" if getattr(reply, "tool_calls", None) else "synthesized",
        }

    def finalize_report(state: DiagState) -> dict[str, Any]:
        """节点 4：推送 100% 完成进度事件，完成整条排障流水线收口。"""
        writer = get_stream_writer()
        writer(
            {
                "stage": "completed",
                "percent": 100,
                "detail": f"{state['service_name']} 排障诊断流已完成",
            }
        )
        return {"stage": "completed"}

    builder = StateGraph(DiagState)
    builder.add_node("prepare_context", prepare_context)
    builder.add_node("diagnose_agent", RunnableLambda(_diagnose_sync, afunc=_diagnose_async))
    # handle_tool_errors=True：先经 StreamToolCallHandler 发射 tool-error，再回传错误消息供模型降级
    builder.add_node("tools", ToolNode(tools, handle_tool_errors=True))
    builder.add_node("finalize_report", finalize_report)

    builder.add_edge(START, "prepare_context")
    builder.add_edge("prepare_context", "diagnose_agent")
    builder.add_conditional_edges(
        "diagnose_agent",
        _route_after_diagnose,
        {"tools": "tools", "finalize_report": "finalize_report"},
    )
    builder.add_edge("tools", "diagnose_agent")
    builder.add_edge("finalize_report", END)

    return builder.compile()


# endregion build-graph


# region consume-stream
class _StreamAccumulator:
    """将 LangGraph 四通道 `(mode, payload)` 事件流统一规整为结构化事件列表与汇总统计。"""

    def __init__(
        self,
        *,
        on_event: Callable[[StreamEventRecord], None] | None = None,
    ) -> None:
        self._start = time.perf_counter()
        self._on_event = on_event
        self.events: list[StreamEventRecord] = []
        self.stats = ChannelStats()
        self._tool_names: dict[str, str] = {}
        self._token_parts: list[str] = []

    def _emit(
        self,
        *,
        channel: StreamChannel,
        event_type: str,
        source: str,
        summary: str,
        payload: dict[str, Any],
    ) -> None:
        record = StreamEventRecord(
            seq=len(self.events) + 1,
            elapsed_ms=round((time.perf_counter() - self._start) * 1000.0, 1),
            channel=channel,
            event_type=event_type,
            source=source,
            summary=summary,
            payload=payload,
        )
        self.events.append(record)
        if self._on_event is not None:
            self._on_event(record)

    def _feed_custom(self, payload: Any) -> None:
        data = payload if isinstance(payload, dict) else {"value": payload}
        self.stats.custom_events += 1
        stage = str(data.get("stage", "custom"))
        percent = data.get("percent")
        detail = str(data.get("detail", data))
        prefix = f"{percent}% · " if percent is not None else ""
        self._emit(
            channel="custom",
            event_type=stage,
            source="stream_writer",
            summary=f"{prefix}{detail}",
            payload=data,
        )

    def _feed_tools(self, payload: Any) -> None:
        data = payload if isinstance(payload, dict) else {}
        ev_name = str(data.get("event", "tool-event"))
        call_id = str(data.get("tool_call_id", ""))
        if ev_name == "tool-started":
            tool_name = str(data.get("tool_name", "unknown_tool"))
            self._tool_names[call_id] = tool_name
            self.stats.tool_started += 1
            summary = f"启动工具 {tool_name}({data.get('input', {})})"
            safe_payload: dict[str, Any] = {"tool_call_id": call_id, "tool_name": tool_name}
        elif ev_name == "tool-output-delta":
            tool_name = self._tool_names.get(call_id, "tool")
            self.stats.tool_output_deltas += 1
            delta = data.get("delta")
            if isinstance(delta, dict):
                delta_text = str(
                    delta.get("line") or delta.get("query") or delta.get("detail") or delta
                )
            else:
                delta_text = str(delta)
            summary = f"增量片段：{delta_text}"
            safe_payload = {"tool_call_id": call_id, "delta": delta}
        elif ev_name == "tool-finished":
            tool_name = self._tool_names.get(call_id, "tool")
            self.stats.tool_finished += 1
            output_obj = data.get("output")
            out_text = str(getattr(output_obj, "content", output_obj))
            summary = f"完成返回：{out_text[:72]}"
            safe_payload = {"tool_call_id": call_id, "output": out_text}
        elif ev_name == "tool-error":
            tool_name = self._tool_names.get(call_id, "tool")
            self.stats.tool_errors += 1
            err_msg = str(data.get("message", "unknown error"))
            summary = f"工具异常：{err_msg}"
            safe_payload = {"tool_call_id": call_id, "message": err_msg}
        else:
            tool_name = self._tool_names.get(call_id, "tool")
            summary = str(data)
            safe_payload = {"tool_call_id": call_id}

        self._emit(
            channel="tools",
            event_type=ev_name,
            source=tool_name,
            summary=summary,
            payload=safe_payload,
        )

    def _feed_updates(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        for node_name, diff in payload.items():
            self.stats.update_events += 1
            diff_keys = sorted(diff.keys()) if isinstance(diff, dict) else []
            stage_val = diff.get("stage") if isinstance(diff, dict) else None
            stage_note = f"（stage={stage_val}）" if stage_val else ""
            self._emit(
                channel="updates",
                event_type="node-update",
                source=str(node_name),
                summary=f"节点完成，写入键：{', '.join(diff_keys)}{stage_note}",
                payload={"node": str(node_name), "keys": diff_keys},
            )

    def _feed_messages(self, payload: Any) -> None:
        chunk, meta = payload
        node_name = str(meta.get("langgraph_node", "")) if isinstance(meta, dict) else ""
        # 生产铁律：messages 通道会混入 ToolMessage 与空工具调用块，必须严格过滤来源节点与文本块
        if (
            node_name != "diagnose_agent"
            or not isinstance(chunk, AIMessageChunk)
            or not isinstance(chunk.content, str)
            or not chunk.content
        ):
            self.stats.ignored_message_events += 1
            return

        self.stats.message_chunks += 1
        self._token_parts.append(chunk.content)
        self._emit(
            channel="messages",
            event_type="token-chunk",
            source=node_name,
            summary=chunk.content,
            payload={"text": chunk.content, "chunk_index": self.stats.message_chunks},
        )

    def feed(self, mode: str, payload: Any) -> None:
        """按流通道分派单条 `(mode, payload)` 事件。"""
        handlers: dict[str, Callable[[Any], None]] = {
            "custom": self._feed_custom,
            "tools": self._feed_tools,
            "updates": self._feed_updates,
            "messages": self._feed_messages,
        }
        handler = handlers.get(mode)
        if handler is not None:
            handler(payload)

    def build_report(
        self,
        *,
        scenario: ScenarioName,
        service_name: str,
        execution_mode: Literal["sync", "async"],
    ) -> StreamDiagnosisReport:
        """收口生成完整的强类型流式排障报告。"""
        return StreamDiagnosisReport(
            scenario=scenario,
            service_name=service_name,
            execution_mode=execution_mode,
            events=self.events,
            stats=self.stats,
            final_report="".join(self._token_parts).strip(),
            total_elapsed_ms=round((time.perf_counter() - self._start) * 1000.0, 1),
        )


def _prepare_diagnosis_run(
    scenario: ScenarioName,
    *,
    model: BaseChatModel | None,
    tier: ModelTier,
    settings: Settings | None,
) -> tuple[Any, str, DiagState]:
    """校验场景、构造排障图与初始状态，供同步/异步入口共同复用。"""
    if scenario not in SCENARIO_PROMPTS:
        valid = ", ".join(SCENARIO_PROMPTS)
        raise ValueError(f"未知流式排障场景：{scenario!r}，可选值为：{valid}。")
    service_name, user_prompt = SCENARIO_PROMPTS[scenario]
    graph = build_stream_diag_graph(
        model=model,
        fail_metrics=(scenario == "tool-error"),
        tier=tier,
        settings=settings,
    )
    initial_state: DiagState = {
        "messages": [HumanMessage(content=user_prompt)],
        "service_name": service_name,
        "stage": "init",
        "tool_rounds": 0,
    }
    return graph, service_name, initial_state


def run_stream_diagnosis(
    scenario: ScenarioName = "incident",
    *,
    tier: ModelTier = "fast",
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
    on_event: Callable[[StreamEventRecord], None] | None = None,
) -> StreamDiagnosisReport:
    """同步消费四通道原生流并返回完整诊断报告。"""
    graph, service_name, initial_state = _prepare_diagnosis_run(
        scenario,
        model=model,
        tier=tier,
        settings=settings,
    )
    acc = _StreamAccumulator(on_event=on_event)
    for mode, payload in graph.stream(initial_state, stream_mode=STREAM_MODES):
        acc.feed(mode, payload)
    return acc.build_report(
        scenario=scenario,
        service_name=service_name,
        execution_mode="sync",
    )


async def arun_stream_diagnosis(
    scenario: ScenarioName = "incident",
    *,
    tier: ModelTier = "fast",
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
    on_event: Callable[[StreamEventRecord], None] | None = None,
) -> StreamDiagnosisReport:
    """异步消费四通道原生流并返回完整诊断报告（原生走 `ainvoke`，可直接衔接 FastAPI SSE）。"""
    graph, service_name, initial_state = _prepare_diagnosis_run(
        scenario,
        model=model,
        tier=tier,
        settings=settings,
    )
    acc = _StreamAccumulator(on_event=on_event)
    async for mode, payload in graph.astream(initial_state, stream_mode=STREAM_MODES):
        acc.feed(mode, payload)
    return acc.build_report(
        scenario=scenario,
        service_name=service_name,
        execution_mode="async",
    )


# endregion consume-stream
