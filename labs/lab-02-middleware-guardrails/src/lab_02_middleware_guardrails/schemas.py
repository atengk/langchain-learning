"""Lab 02 护栏策略配置与审计报告强类型契约。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


# region guardrail-schemas
@dataclass(frozen=True)
class GuardrailPolicyConfig:
    """洋葱护栏栈的可调策略参数，供各演示场景与单元测试按需收敛阈值。"""

    max_model_calls: int = 6
    model_limit_exit_behavior: Literal["end", "error"] = "end"
    max_tool_calls: int = 6
    model_max_retries: int = 1
    tool_max_retries: int = 2
    retry_initial_delay: float = 0.05
    summary_trigger_messages: int = 8
    summary_keep_messages: int = 3
    clear_tool_trigger_tokens: int = 900
    clear_tool_keep: int = 1
    enable_summarization: bool = True
    enable_context_editing: bool = True
    enable_cn_id_block: bool = True
    verify_policy_fail_times: int = 0


@dataclass(frozen=True)
class GuardrailEvent:
    """单条护栏中间件执行事件记录，用于终端审计表与测试断言。"""

    layer: str
    action: str
    detail: str
    elapsed_ms: float = 0.0


@dataclass(frozen=True)
class ModelCallSnapshot:
    """内层探针在单次模型调用前捕获的真实请求快照（位于 ContextEditingMiddleware 内层）。"""

    call_index: int
    model_label: str
    message_count: int
    cleared_tool_messages: int
    has_summary_message: bool
    user_preview: str


@dataclass(frozen=True)
class GuardrailRunReport:
    """敏感工单审计单次执行的完整结果与护栏观测报告。"""

    raw_query: str
    sanitized_query: str
    final_answer: str
    blocked: bool = False
    block_reason: str | None = None
    model_calls: int = 0
    fallback_used: bool = False
    summarization_triggered: bool = False
    cleared_tool_count: int = 0
    model_limit_reached: bool = False
    events: list[GuardrailEvent] = field(default_factory=list)
    model_snapshots: list[ModelCallSnapshot] = field(default_factory=list)


# endregion guardrail-schemas
