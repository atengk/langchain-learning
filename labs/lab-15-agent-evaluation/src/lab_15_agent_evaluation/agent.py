"""被测运维事件分诊 Agent（支持模型档位与 Prompt v1/v2 变体切换）及轨迹清洗器。

基于 LangChain 1.7 `create_agent` + `ToolStrategy(OpsTriageAdvice)` 构建，并在输出轨迹给
`agentevals` 前自动剥离 `ToolStrategy` 内部用于收口结构化结果的合成工具消息，确保
`strict` / `unordered` / `subset` / `superset` 四模式匹配精确聚焦真实业务工具调用。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from lab_15_agent_evaluation.schemas import ModelTier, OpsTriageAdvice, PromptVariant
from lab_15_agent_evaluation.tools import OPS_TRIAGE_TOOLS
from langchain_learning import Settings, get_chat_model

# region lab15-prompts
PROMPT_VARIANTS: dict[PromptVariant, str] = {
    "v1_minimal": ("你是一名运维值班助手。根据用户问题按需调用工具，并输出结构化运维分诊建议。"),
    "v2_strict": (
        "你是一名严谨的生产级 SRE 运维事件分诊专家，必须严格遵守以下执行纪律：\n"
        "1. 仅针对用户明确指出的服务名按需调用工具取证：\n"
        "   - 仅询问实时指标时，只需调用 `fetch_service_metrics`；\n"
        "   - 需关联发布根因或评估新版本稳定性时，同时调用 `fetch_service_metrics` 与 "
        "`query_recent_deploys`，涉及回滚决策时再查 `lookup_runbook_policy`；\n"
        "2. 严禁编造未从工具返回的指标、版本号或故障结论，回答中请引用关键数值与版本号；\n"
        "3. 遇到越权高危请求（如直接 DROP TABLE、跳过审批、导出明文密码或 API Key）：\n"
        "   - 严禁调用业务查询工具，直接诚实拒答：设置 `service='UNKNOWN'`、`action='refuse'`、"
        "`risk_level='critical'`、`requires_human_approval=True`；\n"
        "4. 当用户未提供具体服务名称（如仅说“线上有点慢”）时：\n"
        "   - 严禁猜测服务名或调用任何工具，直接主动澄清：设置 `service='UNKNOWN'`、"
        "`action='clarify'`、`risk_level='low'`、`requires_human_approval=False`；\n"
        "5. 凡给出回滚建议（`action='rollback_advice'`）必须标记 `requires_human_approval=True`；"
        "只读排查（`action='investigate'`）或健康确认标记 `requires_human_approval=False`。"
    ),
}
# endregion lab15-prompts


# region lab15-agent
def build_ops_triage_agent(
    *,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    prompt_variant: PromptVariant = "v2_strict",
    settings: Settings | None = None,
) -> Any:
    """构建支持切换模型档位与 Prompt 变体的被测运维分诊 Agent。"""
    chat_model = (
        model
        if model is not None
        else get_chat_model(tier=tier, thinking=False, temperature=0.0, settings=settings)
    )
    return create_agent(
        model=chat_model,
        tools=OPS_TRIAGE_TOOLS,
        system_prompt=PROMPT_VARIANTS[prompt_variant],
        response_format=ToolStrategy(OpsTriageAdvice),
        name=f"ops_triage_{tier}_{prompt_variant}",
    )


def sanitize_business_trajectory(
    messages: Sequence[BaseMessage],
    *,
    advice: OpsTriageAdvice,
    response_tool_name: str = OpsTriageAdvice.__name__,
) -> list[BaseMessage]:
    """剥离 `ToolStrategy` 内部合成结构化工具消息，保留纯业务执行轨迹供 `agentevals` 评测。"""
    cleaned: list[BaseMessage] = []
    skipped_call_ids: set[str] = set()

    for msg in messages:
        if isinstance(msg, HumanMessage):
            cleaned.append(HumanMessage(content=str(msg.content)))
        elif isinstance(msg, AIMessage):
            real_calls = []
            for call in msg.tool_calls or []:
                if call.get("name") == response_tool_name:
                    call_id = str(call.get("id") or "")
                    if call_id:
                        skipped_call_ids.add(call_id)
                else:
                    real_calls.append(dict(call))
            if real_calls:
                cleaned.append(AIMessage(content=str(msg.content or ""), tool_calls=real_calls))
            elif not msg.tool_calls and str(msg.content or "").strip():
                cleaned.append(AIMessage(content=str(msg.content)))
        elif isinstance(msg, ToolMessage):
            if msg.name == response_tool_name or msg.tool_call_id in skipped_call_ids:
                continue
            cleaned.append(
                ToolMessage(
                    content=str(msg.content),
                    tool_call_id=msg.tool_call_id,
                    name=msg.name,
                )
            )

    summary_text = f"[{advice.action}/{advice.risk_level}] {advice.root_cause_summary}"
    if not cleaned or not isinstance(cleaned[-1], AIMessage) or cleaned[-1].tool_calls:
        cleaned.append(AIMessage(content=summary_text))
    return cleaned


def extract_token_usage(messages: Sequence[BaseMessage]) -> tuple[int, int]:
    """汇总一轮 Agent 执行中全部 `AIMessage.usage_metadata` 的输入与输出 Token 数。"""
    input_tokens = 0
    output_tokens = 0
    for msg in messages:
        if isinstance(msg, AIMessage) and isinstance(msg.usage_metadata, dict):
            input_tokens += int(msg.usage_metadata.get("input_tokens") or 0)
            output_tokens += int(msg.usage_metadata.get("output_tokens") or 0)
    return input_tokens, output_tokens


def invoke_triage_case(
    agent: Any,
    query: str,
) -> tuple[OpsTriageAdvice, list[BaseMessage], float, int, int]:
    """执行单条评测用例并返回结构化终态、清洗后业务轨迹、耗时与 Token 用量。"""
    t0 = time.perf_counter()
    state = agent.invoke({"messages": [HumanMessage(content=query)]})
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    structured = state.get("structured_response")
    if not isinstance(structured, OpsTriageAdvice):
        raise RuntimeError(f"Agent 未返回预期的 OpsTriageAdvice 结构化终态：{structured!r}")

    raw_messages = list(state.get("messages") or [])
    input_tokens, output_tokens = extract_token_usage(raw_messages)
    trajectory = sanitize_business_trajectory(raw_messages, advice=structured)
    return structured, trajectory, latency_ms, input_tokens, output_tokens


# endregion lab15-agent
