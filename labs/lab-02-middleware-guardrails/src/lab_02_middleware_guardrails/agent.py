"""Lab 02 金融/客服敏感工单审计 Agent 组装与受护栏执行入口。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from langchain.agents import create_agent
from langchain.agents.middleware import PIIDetectionError
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage

from lab_02_middleware_guardrails.middlewares import (
    GuardrailAuditRecorder,
    build_guardrail_stack,
)
from lab_02_middleware_guardrails.schemas import GuardrailPolicyConfig, GuardrailRunReport
from lab_02_middleware_guardrails.tools import build_dispute_tools
from langchain_learning.models import get_chat_model

AUDIT_SYSTEM_PROMPT = """你是一名严谨的金融客服合规审计专家。
处理信用卡或账户争议工单时，必须遵守以下原则：
1. 优先调用 `query_dispute_ticket` 核查工单明细；需要排查重复扣款明细时调用 `fetch_account_ledger`；
   给出暂赔或拒付建议前必须调用 `verify_risk_policy` 核验风控规则。
2. 所有工具返回的敏感个人信息均已由系统中间件脱敏，严禁要求客户补充身份证号等高危隐私。
3. 回答简洁清晰，列出已核查事实、命中的风控规则与下一步处置建议。
"""


# region build-agent
def build_guarded_audit_agent(
    model: BaseChatModel | None = None,
    *,
    fallback_model: BaseChatModel | None = None,
    summarizer_model: BaseChatModel | None = None,
    tier: Literal["fast", "smart"] = "fast",
    policy: GuardrailPolicyConfig | None = None,
) -> tuple[Any, GuardrailAuditRecorder]:
    """基于 LangChain 1.7 `create_agent` 构造挂载洋葱护栏栈的客服工单审计 Agent。

    Args:
        model: 主对话模型；缺省时由公共模型工厂按 `tier` 创建。
        fallback_model: 降级备选模型；缺省时由模型工厂创建 `fast` 档位模型。
        summarizer_model: 长上下文摘要模型；缺省时由模型工厂创建 `fast` 档位模型。
        tier: 主模型默认能力档位（`fast` 或 `smart`）。
        policy: 护栏策略配置；缺省使用生产推荐默认阈值。

    Returns:
        `(compiled_agent, audit_recorder)` 二元组。
    """
    cfg = policy or GuardrailPolicyConfig()
    primary = model or get_chat_model(tier=tier, thinking=False, temperature=0.0)
    backup = fallback_model or get_chat_model(tier="fast", thinking=False, temperature=0.0)
    summarizer = (
        summarizer_model or get_chat_model(tier="fast", thinking=False, temperature=0.0)
        if cfg.enable_summarization
        else None
    )

    recorder = GuardrailAuditRecorder(primary_model_id=id(primary))
    tools = build_dispute_tools(verify_policy_fail_times=cfg.verify_policy_fail_times)
    middleware = build_guardrail_stack(
        policy=cfg,
        recorder=recorder,
        fallback_model=backup,
        summarizer_model=summarizer,
    )

    agent = create_agent(
        model=primary,
        tools=tools,
        system_prompt=AUDIT_SYSTEM_PROMPT,
        middleware=middleware,
        name="guarded_dispute_audit_agent",
    )
    return agent, recorder


# endregion build-agent


# region run-audit
def run_guarded_audit(
    user_query: str,
    *,
    history_messages: Sequence[BaseMessage | dict[str, Any]] = (),
    model: BaseChatModel | None = None,
    fallback_model: BaseChatModel | None = None,
    summarizer_model: BaseChatModel | None = None,
    tier: Literal["fast", "smart"] = "fast",
    policy: GuardrailPolicyConfig | None = None,
    raise_on_block: bool = False,
) -> GuardrailRunReport:
    """运行受洋葱护栏保护的敏感工单审计并返回完整审计观测报告。"""
    agent, recorder = build_guarded_audit_agent(
        model=model,
        fallback_model=fallback_model,
        summarizer_model=summarizer_model,
        tier=tier,
        policy=policy,
    )
    messages: list[Any] = [*history_messages, {"role": "user", "content": user_query}]

    try:
        state = agent.invoke({"messages": messages})
    except PIIDetectionError as exc:
        recorder.record(
            layer="pii_middleware",
            action="blocked",
            detail=f"命中高危 PII ({exc.pii_type})，已触发合规硬阻断",
        )
        if raise_on_block:
            raise
        return recorder.to_report(
            fallback_raw_query=user_query,
            sanitized_override="[BLOCKED_BY_PII_POLICY]",
            final_answer=(
                f"请求已被合规护栏阻断：检测到高危敏感信息类型 `{exc.pii_type}`，请去除后再提交。"
            ),
            blocked=True,
            block_reason=f"PIIDetectionError({exc.pii_type})",
        )

    result_messages = list(state.get("messages") or [])
    ai_messages = [
        m for m in result_messages if isinstance(m, AIMessage) and str(m.content).strip()
    ]
    final_answer = str(ai_messages[-1].content) if ai_messages else ""

    return recorder.to_report(
        fallback_raw_query=user_query,
        final_answer=final_answer,
    )


# endregion run-audit
