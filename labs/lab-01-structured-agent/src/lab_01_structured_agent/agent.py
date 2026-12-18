"""Lab 01 工单智能分诊 Agent 构建、执行轨迹采集与 LCEL 原语对照。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.prompts import ChatPromptTemplate

from lab_01_structured_agent.schemas import AlertQuickTag, TicketTriageResult
from lab_01_structured_agent.tools import TRIAGE_TOOLS
from langchain_learning.models import get_chat_model

TRIAGE_SYSTEM_PROMPT = """你是一名严谨的生产级研发值班分诊专家。
接到故障工单或告警请求后，必须严格按以下流程取证并输出结构化分诊结论：
1. 先调用 `lookup_ticket` 查询工单详情；若返回 `INVALID_TICKET_FORMAT` 或 `TICKET_NOT_FOUND`，
   请根据返回的 `active_tickets` 线索与用户描述中的编号片段自动修正并重试（最多重试一次）；
   若仍无法匹配，则据实输出降级结论（`ticket_id="UNKNOWN"`，`requires_human_approval=False`）。
2. 确认受影响微服务后，调用 `check_recent_release` 与 `get_service_owner` 补齐发布变更和责任团队。
3. 严禁编造工具未返回的指标、版本号或负责人；
   涉及回滚、限流或重启等生产写操作必须标记 `requires_human_approval=True`。
"""


@dataclass(frozen=True)
class ToolCallTrace:
    """单次工具调用轨迹记录，供终端渲染与评测断言复用。"""

    tool_name: str
    args: dict[str, Any]
    ok: bool
    summary: str


@dataclass(frozen=True)
class TriageRunReport:
    """工单分诊单次执行的完整结果快照。"""

    query: str
    result: TicketTriageResult
    tool_traces: list[ToolCallTrace] = field(default_factory=list)


# region build-agent
def build_triage_agent(
    model: BaseChatModel | None = None,
    *,
    tier: Literal["fast", "smart"] = "fast",
    thinking: bool = False,
) -> Any:
    """基于 LangChain 1.7 `create_agent` 构建强类型工单分诊 Agent。

    使用 `ToolStrategy(TicketTriageResult)` 确保在阿里云百炼、Ollama 及任意 OpenAI
    兼容端点与离线测试替身下均能 100% 稳定触发 Pydantic 校验闭环。

    Args:
        model: 可选显式模型实例（单测传入离线测试替身，缺省由模型工厂创建）。
        tier: 模型能力档位（`fast` 对应 `qwen3.8-flash`，`smart` 对应 `qwen4-max`）。
        thinking: 百炼端点下是否开启深度思考模式。

    Returns:
        编译完成的 LangGraph `CompiledStateGraph` 实例。
    """
    chat_model = model or get_chat_model(tier=tier, thinking=thinking, temperature=0.0)
    return create_agent(
        model=chat_model,
        tools=TRIAGE_TOOLS,
        system_prompt=TRIAGE_SYSTEM_PROMPT,
        response_format=ToolStrategy(TicketTriageResult),
        name="ticket_triage_agent",
    )


# endregion build-agent


def _extract_tool_traces(messages: list[Any]) -> list[ToolCallTrace]:
    """从 Agent 返回的消息历史中按调用顺序提取工具调用与返回状态轨迹。"""
    pending_calls: dict[str, tuple[str, dict[str, Any]]] = {}
    traces: list[ToolCallTrace] = []

    for msg in messages:
        if isinstance(msg, AIMessage) and msg.tool_calls:
            for call in msg.tool_calls:
                call_id = str(call.get("id") or "")
                pending_calls[call_id] = (str(call.get("name") or ""), dict(call.get("args") or {}))
        elif isinstance(msg, ToolMessage):
            tool_name = msg.name or pending_calls.get(msg.tool_call_id, ("unknown", {}))[0]
            # 跳过 ToolStrategy 内部用于收口结构化输出的虚拟工具消息
            if tool_name == TicketTriageResult.__name__:
                continue
            args = pending_calls.get(msg.tool_call_id, (tool_name, {}))[1]
            raw_content = str(msg.content)
            ok = True
            summary = raw_content[:72]
            try:
                parsed = json.loads(raw_content)
                if isinstance(parsed, dict) and "ok" in parsed:
                    ok = bool(parsed["ok"])
                    if ok:
                        summary = "查证成功"
                    else:
                        code = parsed.get("error_code", "ERROR")
                        detail = parsed.get("message", "")
                        summary = f"{code}: {detail}"
            except json.JSONDecodeError:
                pass
            traces.append(ToolCallTrace(tool_name=tool_name, args=args, ok=ok, summary=summary))
    return traces


# region run-triage
def run_triage(
    user_query: str,
    *,
    model: BaseChatModel | None = None,
    tier: Literal["fast", "smart"] = "fast",
    thinking: bool = False,
) -> TriageRunReport:
    """运行工单分诊 Agent 并返回强类型分诊结论与工具轨迹。"""
    agent = build_triage_agent(model=model, tier=tier, thinking=thinking)
    state = agent.invoke({"messages": [{"role": "user", "content": user_query}]})
    structured = state.get("structured_response")
    if not isinstance(structured, TicketTriageResult):
        raise RuntimeError(f"未获得预期的 TicketTriageResult 结构化输出，实际返回：{structured!r}")
    traces = _extract_tool_traces(list(state.get("messages") or []))
    return TriageRunReport(query=user_query, result=structured, tool_traces=traces)


# endregion run-triage


# region lcel-primitive
def classify_alert_lcel(
    alert_text: str,
    *,
    model: BaseChatModel | None = None,
) -> AlertQuickTag:
    """LCEL (`|`) 轻量原语示例：仅用于无工具、无循环的单步结构化提取。"""
    chat_model = model or get_chat_model(tier="fast", thinking=False, temperature=0.0)
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", "你是告警快筛器，仅从单条告警文本中提取服务名、紧急度与一句话摘要。"),
            ("human", "{alert_text}"),
        ]
    )
    chain = prompt | chat_model.with_structured_output(AlertQuickTag)
    return chain.invoke({"alert_text": alert_text})


# endregion lcel-primitive
