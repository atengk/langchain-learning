"""Lab 02 LangChain 1.7 洋葱护栏中间件栈、自定义装饰器中间件与瞬态故障代理。

遵循“外 → 内进入、内 → 外返回”的洋葱执行模型，严格分层编排：
1. 外层自定义审计装饰器（`@before_agent` / `@after_agent` / `@wrap_tool_call`）
2. 4 条 `PIIMiddleware`（身份证号硬阻断置顶 + 邮箱/银行卡/中文手机号三向脱敏）
3. 成本与循环熔断（`ModelCallLimitMiddleware` + `ToolCallLimitMiddleware`）
4. 上下文工程（`SummarizationMiddleware` + `ContextEditingMiddleware(ClearToolUsesEdit)`）
5. 内层请求副本探针（`@wrap_model_call`）
6. 高可用容错层（`ModelFallbackMiddleware` 外包
   `ModelRetryMiddleware(on_failure="error")` + `ToolRetryMiddleware`）

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from langchain.agents.middleware import (
    AgentMiddleware,
    ClearToolUsesEdit,
    ContextEditingMiddleware,
    ModelCallLimitMiddleware,
    ModelFallbackMiddleware,
    ModelRequest,
    ModelRetryMiddleware,
    PIIMiddleware,
    SummarizationMiddleware,
    ToolCallLimitMiddleware,
    ToolCallRequest,
    ToolRetryMiddleware,
    after_agent,
    before_agent,
    wrap_model_call,
    wrap_tool_call,
)
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.tools import BaseTool
from pydantic import ConfigDict

from lab_02_middleware_guardrails.schemas import (
    GuardrailEvent,
    GuardrailPolicyConfig,
    GuardrailRunReport,
    ModelCallSnapshot,
)

# 中国大陆 11 位手机号与 18 位身份证号正则（用于自定义 PIIMiddleware 检测器）
CN_PHONE_REGEX = r"(?<!\d)1[3-9]\d{9}(?!\d)"
CN_ID_CARD_REGEX = (
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])"
    r"(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)


def _has_summary_message(messages: Sequence[Any]) -> bool:
    """判断消息列表中是否已包含 `SummarizationMiddleware` 生成的摘要消息。"""
    return any(
        isinstance(m, HumanMessage) and m.additional_kwargs.get("lc_source") == "summarization"
        for m in messages
    )


def _describe_model(model: BaseChatModel) -> str:
    """提取模型的可读标识，用于审计事件与降级观测。"""
    model_label = getattr(model, "model_label", None)
    if model_label:
        return str(model_label)
    model_name = getattr(model, "model_name", None) or getattr(model, "model", None)
    if model_name:
        return str(model_name)
    return model._llm_type


class _FaultCounter:
    """跨 `bind_tools` 派生实例共享的瞬态故障计数器。"""

    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.attempts = 0

    def should_fail(self) -> bool:
        self.attempts += 1
        return self.attempts <= self.fail_times


class TransientFaultChatModel(BaseChatModel):
    """可控瞬态故障模型代理，用于在真网实跑与离线测试中确定性演练重试与主备降级。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    target: BaseChatModel
    counter: _FaultCounter
    error_message: str = "主通道 503 Service Unavailable"
    model_label: str = "primary-fault-injected"

    @classmethod
    def wrap(
        cls,
        target: BaseChatModel,
        *,
        fail_times: int = 2,
        error_message: str = "主通道 503 Service Unavailable",
        model_label: str = "primary-channel (503-injected)",
    ) -> TransientFaultChatModel:
        """包装目标模型，使其前 `fail_times` 次调用抛出 `ConnectionError`。"""
        return cls(
            target=target,
            counter=_FaultCounter(fail_times=fail_times),
            error_message=error_message,
            model_label=model_label,
        )

    @property
    def _llm_type(self) -> str:
        return "transient-fault-chat-model"

    def _raise_if_fault(self) -> None:
        if self.counter.should_fail():
            raise ConnectionError(f"{self.error_message}（第 {self.counter.attempts} 次尝试）")

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, AIMessage]:
        """保持 `create_agent` 工具绑定契约并共享瞬态故障计数。"""
        bound_target = self.target.bind_tools(tools, tool_choice=tool_choice, **kwargs)

        def _invoke(messages: Any) -> AIMessage:
            self._raise_if_fault()
            return bound_target.invoke(messages)

        async def _ainvoke(messages: Any) -> AIMessage:
            self._raise_if_fault()
            return await bound_target.ainvoke(messages)

        return RunnableLambda(_invoke, afunc=_ainvoke)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self._raise_if_fault()
        reply = self.target.invoke(messages, stop=stop, **kwargs)
        return ChatResult(generations=[ChatGeneration(message=reply)])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self._raise_if_fault()
        reply = await self.target.ainvoke(messages, stop=stop, **kwargs)
        return ChatResult(generations=[ChatGeneration(message=reply)])


@dataclass
class GuardrailAuditRecorder:
    """单次运行态的护栏事件与模型请求快照收集器。"""

    primary_model_id: int
    raw_query: str = ""
    sanitized_query: str = ""
    started_at: float = 0.0
    model_calls: int = 0
    fallback_used: bool = False
    summarization_triggered: bool = False
    cleared_tool_count: int = 0
    model_limit_reached: bool = False
    events: list[GuardrailEvent] = field(default_factory=list)
    model_snapshots: list[ModelCallSnapshot] = field(default_factory=list)

    def record(self, layer: str, action: str, detail: str, elapsed_ms: float = 0.0) -> None:
        """追加一条护栏执行事件。"""
        self.events.append(
            GuardrailEvent(
                layer=layer,
                action=action,
                detail=detail,
                elapsed_ms=round(elapsed_ms, 2),
            )
        )

    def to_report(
        self,
        *,
        fallback_raw_query: str,
        final_answer: str,
        blocked: bool = False,
        block_reason: str | None = None,
        sanitized_override: str | None = None,
    ) -> GuardrailRunReport:
        """将当前累计的护栏观测态封装为不可变 `GuardrailRunReport`。"""
        return GuardrailRunReport(
            raw_query=self.raw_query or fallback_raw_query,
            sanitized_query=sanitized_override or self.sanitized_query or fallback_raw_query,
            final_answer=final_answer,
            blocked=blocked,
            block_reason=block_reason,
            model_calls=self.model_calls,
            fallback_used=self.fallback_used,
            summarization_triggered=self.summarization_triggered,
            cleared_tool_count=self.cleared_tool_count,
            model_limit_reached=self.model_limit_reached,
            events=list(self.events),
            model_snapshots=list(self.model_snapshots),
        )


# region custom-middlewares
def build_audit_middlewares(
    recorder: GuardrailAuditRecorder,
) -> tuple[list[AgentMiddleware[Any, Any]], list[AgentMiddleware[Any, Any]]]:
    """用官方装饰器构造外层审计与内层请求探针中间件。

    Returns:
        `(outer_middlewares, inner_probe_middlewares)` 元组：
        - 外层中间件在最外围记录会话起止、原始输入与最终工具结果；
        - 内层探针位于 `ContextEditingMiddleware` 之内，捕获实际发往模型的脱敏/裁剪后快照。
    """

    @before_agent(name="guardrail_audit_start")
    def audit_before_agent(state: dict[str, Any], runtime: Any) -> None:
        recorder.started_at = time.perf_counter()
        messages = state.get("messages") or []
        human_msgs = [m for m in messages if isinstance(m, HumanMessage)]
        if human_msgs:
            recorder.raw_query = str(human_msgs[-1].content)
        recorder.record(
            layer="custom:before_agent",
            action="enter",
            detail=f"进入护栏管道，初始消息数={len(messages)}",
        )

    @after_agent(name="guardrail_audit_end")
    def audit_after_agent(state: dict[str, Any], runtime: Any) -> None:
        elapsed_ms = (time.perf_counter() - recorder.started_at) * 1000.0
        messages = state.get("messages") or []
        if _has_summary_message(messages):
            recorder.summarization_triggered = True
        if any(
            isinstance(m, AIMessage) and "Model call limits exceeded" in str(m.content)
            for m in messages
        ):
            recorder.model_limit_reached = True
            recorder.record(
                layer="call_limit",
                action="model_limit_reached",
                detail="触发 ModelCallLimitMiddleware 熔断上限，安全收口对话",
            )
        recorder.record(
            layer="custom:after_agent",
            action="exit",
            detail=f"护栏管道收口，最终消息数={len(messages)}",
            elapsed_ms=elapsed_ms,
        )

    @wrap_tool_call(name="guardrail_tool_audit")
    def audit_tool_call(request: ToolCallRequest, handler: Any) -> Any:
        tool_name = request.tool_call.get("name", "unknown")
        start = time.perf_counter()
        try:
            result = handler(request)
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            recorder.record(
                layer="custom:wrap_tool_call",
                action="tool_error",
                detail=f"{tool_name} 抛出 {type(exc).__name__}: {exc}",
                elapsed_ms=elapsed_ms,
            )
            raise
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        recorder.record(
            layer="custom:wrap_tool_call",
            action="tool_ok",
            detail=f"{tool_name} 执行完成（已通过 PII/重试护栏）",
            elapsed_ms=elapsed_ms,
        )
        return result

    @wrap_model_call(name="guardrail_context_probe")
    def probe_sanitized_model_request(request: ModelRequest[Any], handler: Any) -> Any:
        human_msgs = [m for m in request.messages if isinstance(m, HumanMessage)]
        non_summary_humans = [
            m for m in human_msgs if m.additional_kwargs.get("lc_source") != "summarization"
        ]
        user_preview = str(non_summary_humans[-1].content) if non_summary_humans else ""
        if user_preview and not recorder.sanitized_query:
            recorder.sanitized_query = user_preview
            if recorder.raw_query and user_preview != recorder.raw_query:
                recorder.record(
                    layer="pii_middleware",
                    action="sanitized_input",
                    detail="用户输入 PII 已在送入模型前完成脱敏/掩码",
                )

        cleared_count = sum(
            1
            for m in request.messages
            if isinstance(m, ToolMessage)
            and m.response_metadata.get("context_editing", {}).get("cleared") is True
        )
        has_summary = _has_summary_message(request.messages)
        if cleared_count > recorder.cleared_tool_count:
            recorder.cleared_tool_count = cleared_count
            recorder.record(
                layer="context_editing",
                action="cleared_tools",
                detail=f"ClearToolUsesEdit 已在请求副本中裁剪 {cleared_count} 条历史工具输出",
            )
        if has_summary and not recorder.summarization_triggered:
            recorder.summarization_triggered = True
            recorder.record(
                layer="summarization",
                action="summarized",
                detail="SummarizationMiddleware 已将早期多轮对话压缩为上下文摘要",
            )

        snapshot = ModelCallSnapshot(
            call_index=len(recorder.model_snapshots) + 1,
            model_label=_describe_model(request.model),
            message_count=len(request.messages),
            cleared_tool_messages=cleared_count,
            has_summary_message=has_summary,
            user_preview=user_preview[:80],
        )
        recorder.model_snapshots.append(snapshot)
        return handler(request)

    @wrap_model_call(name="guardrail_model_telemetry")
    def trace_model_attempt(request: ModelRequest[Any], handler: Any) -> Any:
        recorder.model_calls += 1
        is_fallback = id(request.model) != recorder.primary_model_id
        model_label = _describe_model(request.model)
        start = time.perf_counter()
        try:
            response = handler(request)
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            recorder.record(
                layer="model_resilience",
                action="model_error",
                detail=f"模型 {model_label} 调用失败 ({type(exc).__name__}: {exc})",
                elapsed_ms=elapsed_ms,
            )
            raise
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        resolved_label = f"{model_label} (fallback)" if is_fallback else model_label
        if recorder.model_snapshots:
            recorder.model_snapshots[-1] = replace(
                recorder.model_snapshots[-1],
                model_label=resolved_label,
            )
        if is_fallback:
            recorder.fallback_used = True
            recorder.record(
                layer="model_fallback",
                action="fallback_succeeded",
                detail=f"主模型故障，已自动降级至备选模型 {model_label} 完成推理",
                elapsed_ms=elapsed_ms,
            )
        else:
            recorder.record(
                layer="model_call",
                action="model_ok",
                detail=f"模型 {model_label} 正常返回",
                elapsed_ms=elapsed_ms,
            )
        return response

    @wrap_tool_call(name="guardrail_tool_attempt_telemetry")
    def trace_tool_attempt(request: ToolCallRequest, handler: Any) -> Any:
        tool_name = request.tool_call.get("name", "unknown")
        start = time.perf_counter()
        try:
            return handler(request)
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            recorder.record(
                layer="tool_retry",
                action="tool_attempt_failed",
                detail=f"{tool_name} 瞬态失败将触发重试 ({type(exc).__name__}: {exc})",
                elapsed_ms=elapsed_ms,
            )
            raise

    outer: list[AgentMiddleware[Any, Any]] = [
        audit_before_agent,
        audit_after_agent,
        audit_tool_call,
    ]
    inner_probes: list[AgentMiddleware[Any, Any]] = [
        probe_sanitized_model_request,
        trace_model_attempt,
        trace_tool_attempt,
    ]
    return outer, inner_probes


# endregion custom-middlewares


# region onion-stack
def build_guardrail_stack(
    *,
    policy: GuardrailPolicyConfig,
    recorder: GuardrailAuditRecorder,
    fallback_model: BaseChatModel,
    summarizer_model: BaseChatModel | None = None,
) -> list[AgentMiddleware[Any, Any]]:
    """按外 → 内洋葱顺序组装完整护栏中间件栈。"""
    outer_audit, inner_probes = build_audit_middlewares(recorder)
    context_probe, model_telemetry, tool_attempt_telemetry = inner_probes

    pii_layers: list[AgentMiddleware[Any, Any]] = []
    if policy.enable_cn_id_block:
        # 身份证硬阻断置于最外层 PII 规则，防止被通用银行卡正则抢先匹配
        pii_layers.append(
            PIIMiddleware(
                "cn_id_card",
                detector=CN_ID_CARD_REGEX,
                strategy="block",
                apply_to_input=True,
                apply_to_tool_results=False,
                apply_to_output=False,
            )
        )
    pii_layers.extend(
        [
            PIIMiddleware(
                "email",
                strategy="redact",
                apply_to_input=True,
                apply_to_tool_results=True,
                apply_to_output=True,
            ),
            PIIMiddleware(
                "credit_card",
                strategy="mask",
                apply_to_input=True,
                apply_to_tool_results=True,
                apply_to_output=True,
            ),
            PIIMiddleware(
                "cn_phone",
                detector=CN_PHONE_REGEX,
                strategy="mask",
                apply_to_input=True,
                apply_to_tool_results=True,
                apply_to_output=True,
            ),
        ]
    )

    # 成本与循环熔断层：限制单次运行的模型与工具调用上限
    limit_layers: list[AgentMiddleware[Any, Any]] = [
        ModelCallLimitMiddleware(
            run_limit=policy.max_model_calls,
            exit_behavior=policy.model_limit_exit_behavior,
        ),
        ToolCallLimitMiddleware(
            run_limit=policy.max_tool_calls,
            exit_behavior="continue",
        ),
    ]

    # 上下文工程层：严格置于 PII 脱敏之后，防止敏感原文进入摘要器
    context_layers: list[AgentMiddleware[Any, Any]] = []
    if policy.enable_summarization:
        if summarizer_model is None:
            raise ValueError("启用 SummarizationMiddleware 时必须提供 summarizer_model。")
        context_layers.append(
            SummarizationMiddleware(
                model=summarizer_model,
                trigger=("messages", policy.summary_trigger_messages),
                keep=("messages", policy.summary_keep_messages),
            )
        )
    if policy.enable_context_editing:
        context_layers.append(
            ContextEditingMiddleware(
                edits=[
                    ClearToolUsesEdit(
                        trigger=policy.clear_tool_trigger_tokens,
                        keep=policy.clear_tool_keep,
                        placeholder="[cleared: 历史交易流水已由 ClearToolUsesEdit 裁剪]",
                    )
                ]
            )
        )

    # 容错层：ModelFallbackMiddleware 必须位于 ModelRetryMiddleware(on_failure="error") 外层；
    # 若内层沿用默认 on_failure="continue"，重试耗尽会吞掉异常导致降级永不触发。
    resilience_layers: list[AgentMiddleware[Any, Any]] = [
        ModelFallbackMiddleware(fallback_model),
        ModelRetryMiddleware(
            max_retries=policy.model_max_retries,
            on_failure="error",
            initial_delay=policy.retry_initial_delay,
            backoff_factor=1.5,
            jitter=False,
        ),
        ToolRetryMiddleware(
            max_retries=policy.tool_max_retries,
            retry_on=(TimeoutError, ConnectionError, OSError),
            on_failure="continue",
            initial_delay=policy.retry_initial_delay,
            backoff_factor=1.5,
            jitter=False,
        ),
    ]

    return [
        *outer_audit,
        *pii_layers,
        *limit_layers,
        *context_layers,
        context_probe,
        *resilience_layers,
        model_telemetry,
        tool_attempt_telemetry,
    ]


# endregion onion-stack
