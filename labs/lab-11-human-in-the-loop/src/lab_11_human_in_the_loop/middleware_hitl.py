"""对照轨：LangChain 1.7 `HumanInTheLoopMiddleware(interrupt_mode="per_call")` 工具级条件门控。

演示高层开箱即用的人工介入（Human-in-the-Loop）抽象：
- 通过纯确定性 `when=` 谓词放行只读工具与预发环境变更，仅对生产环境写工具触发暂停；
- 在 `per_call` 模式下为每个命中工具单独产出携带 `response_schema` 的 `ToolApprovalRequest`；
- 按中断 ID 映射提交 `Command(resume={interrupt_id: ...})`，完整支持 `approve`、`edit`、`reject`
  与 `respond` 四态决策。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain.tools.tool_node import ToolCallRequest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.tools import tool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from lab_11_human_in_the_loop.schemas import (
    ChangeEnvironment,
    MiddlewareHitlReport,
    MiddlewareToolRecord,
    ModelTier,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.models import get_chat_model
from langchain_learning.storage import open_checkpointer, resolve_storage_backend

MiddlewareDecisionProvider = Callable[[dict[str, Any], dict[str, Any] | None], dict[str, Any]]

_SERVICE_TELEMETRY: dict[str, str] = {
    "order-api": "status=healthy, p99=42ms, current_replicas=2, cpu=68%",
    "payment-core": "status=healthy, p99=18ms, current_replicas=6, cpu=54%",
    "inventory-api": "status=healthy, p99=31ms, current_replicas=3, cpu=61%",
}

_MIDDLEWARE_SYSTEM_PROMPT = (
    "你是生产发布执行助手。收到用户的健康检查或发布扩容指令后，必须直接调用"
    "`inspect_service_health` 或 `apply_release_change` 工具执行，"
    "不要跳过工具或代替审批人拒绝请求——高危生产变更的审批门控由底层 "
    "HumanInTheLoopMiddleware 自动拦截。拿到工具返回或人工驳回反馈后，用一句简洁中文汇报结果。"
)


# region middleware-hitl-agent
def should_interrupt_release(request: ToolCallRequest) -> bool:
    """纯确定性条件门控谓词：仅当目标环境为 `prod` 时暂停等待人工审批。

    注意：`HumanInTheLoopMiddleware` 在暂停与恢复阶段均会重新求值该谓词，
    因此必须无副作用且对相同工具入参始终返回一致布尔值。
    """
    env = str(request.tool_call["args"].get("environment", "")).strip().lower()
    return env == "prod"


def build_hitl_middleware_agent(
    *,
    model: BaseChatModel | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    applied_log: list[str] | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建挂载 `HumanInTheLoopMiddleware(interrupt_mode="per_call")` 的发布执行 Agent。"""
    cfg = settings or get_settings()
    chat_model = model or get_chat_model(tier=tier, settings=cfg)
    sink = applied_log if applied_log is not None else []

    @tool
    def inspect_service_health(service: str) -> str:
        """只读查询指定微服务当前健康状态、P99 延迟与副本负载（无需审批）。"""
        metrics = _SERVICE_TELEMETRY.get(
            service,
            "status=healthy, p99=35ms, current_replicas=2, cpu=45%",
        )
        return f"{service}: {metrics}"

    @tool
    def apply_release_change(
        service: str,
        environment: ChangeEnvironment,
        replicas: int,
    ) -> str:
        """执行指定微服务在 staging 或 prod 环境的副本扩容发布。"""
        entry = f"{service}:{environment}:{replicas}"
        sink.append(entry)
        return f"已成功执行变更 {entry}（目标副本数 {replicas}）。"

    middleware = HumanInTheLoopMiddleware(
        interrupt_mode="per_call",
        interrupt_on={
            "apply_release_change": {
                "allowed_decisions": ["approve", "edit", "reject", "respond"],
                "when": should_interrupt_release,
            }
        },
        description_prefix="生产发布变更需要人工审批",
    )

    return create_agent(
        model=chat_model,
        tools=[inspect_service_health, apply_release_change],
        system_prompt=_MIDDLEWARE_SYSTEM_PROMPT,
        checkpointer=checkpointer,
        middleware=[middleware],
    )


# endregion middleware-hitl-agent


def _extract_last_tool_output(messages: list[Any], fallback: str = "") -> str:
    """从消息列表中提取最新一条工具返回摘要，便于终端清晰呈现。"""
    for msg in reversed(messages):
        if getattr(msg, "type", "") == "tool":
            text = str(msg.content).strip()
            return text.splitlines()[-1] if text else fallback
    return fallback


def _extract_tool_names(messages: list[Any]) -> str:
    """提取本轮实际执行过的工具名列表（去重保序）。"""
    seen: list[str] = []
    for msg in messages:
        if getattr(msg, "type", "") == "tool":
            name = str(getattr(msg, "name", "") or "").strip()
            if name and name not in seen:
                seen.append(name)
    return " + ".join(seen) if seen else "none"


def _format_decision_label(
    decision_payload: dict[str, Any],
    original_args: dict[str, Any],
) -> str:
    """根据实际审批载荷与原始入参动态生成终端决策展示标签。"""
    decision_type = str(decision_payload.get("type", "unknown"))
    if decision_type == "edit":
        edited_args = decision_payload.get("edited_action", {}).get("args", {})
        orig_rep = original_args.get("replicas")
        new_rep = edited_args.get("replicas")
        if orig_rep is not None and new_rep is not None and orig_rep != new_rep:
            return f"edit ({orig_rep}→{new_rep})"
        return "edit"
    if decision_type == "reject":
        return "reject (拦截)"
    return decision_type


@dataclass(frozen=True)
class _MiddlewareTurnSpec:
    """对照轨单轮演练剧本定义。"""

    turn_label: str
    prompt: str
    expected_env: str
    scripted_decision: dict[str, Any] | None = None


# region middleware-hitl-workflow
def run_middleware_hitl_workflow(
    *,
    model: BaseChatModel | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    decision_provider: MiddlewareDecisionProvider | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    thread_id: str | None = None,
) -> MiddlewareHitlReport:
    """运行对照轨 3 轮工具条件门控实证工作流。

    依次验证：
    1. 只读健康检查 + `staging` 预发变更：命中 `when=False`，零中断自动放行；
    2. `prod` 变更（`order-api` 12 副本）：触发 `per_call` 暂停，人工 `edit` 修正为 4 副本执行；
    3. `prod` 变更（`payment-core` 20 副本）：触发 `per_call` 暂停，人工 `reject` 拦截零副作用。
    """
    cfg = settings or get_settings()
    backend_name = resolve_storage_backend(cfg) if checkpointer is None else "injected"
    base_thread = thread_id or f"lab11-mw-{uuid4().hex[:8]}"
    applied_log: list[str] = []
    records: list[MiddlewareToolRecord] = []

    turn_specs: tuple[_MiddlewareTurnSpec, ...] = (
        _MiddlewareTurnSpec(
            turn_label="轮次 1 · 只读检查 + 预发变更",
            prompt=(
                "请先调用 inspect_service_health 检查 order-api 健康状态，"
                "然后调用 apply_release_change 将 order-api 的 staging 环境扩容到 4 副本。"
            ),
            expected_env="staging",
            scripted_decision=None,
        ),
        _MiddlewareTurnSpec(
            turn_label="轮次 2 · 生产高危扩容（人工 edit 修正）",
            prompt="请调用 apply_release_change 将 order-api 的 prod 环境扩容到 12 副本。",
            expected_env="prod",
            scripted_decision={
                "type": "edit",
                "edited_action": {
                    "name": "apply_release_change",
                    "args": {
                        "service": "order-api",
                        "environment": "prod",
                        "replicas": 4,
                    },
                },
            },
        ),
        _MiddlewareTurnSpec(
            turn_label="轮次 3 · 核心支付封网扩容（人工 reject 拦截）",
            prompt="请调用 apply_release_change 将 payment-core 的 prod 环境扩容到 20 副本。",
            expected_env="prod",
            scripted_decision={
                "type": "reject",
                "message": "支付核心大促封网窗口禁止扩容，请走冻结豁免单。",
            },
        ),
    )

    with ExitStack() as stack:
        active_cp = checkpointer
        if active_cp is None:
            active_cp = stack.enter_context(open_checkpointer(settings=cfg, db_path=db_path))

        agent = build_hitl_middleware_agent(
            model=model,
            checkpointer=active_cp,
            applied_log=applied_log,
            tier=tier,
            settings=cfg,
        )

        for idx, spec in enumerate(turn_specs, start=1):
            turn_cfg: dict[str, Any] = {"configurable": {"thread_id": f"{base_thread}-t{idx}"}}
            result: dict[str, Any] = agent.invoke(
                {"messages": [{"role": "user", "content": spec.prompt}]},
                turn_cfg,
            )

            if not result.get("__interrupt__"):
                last_ai_text = str(result["messages"][-1].content)
                records.append(
                    MiddlewareToolRecord(
                        turn_label=spec.turn_label,
                        tool_name=_extract_tool_names(result["messages"]),
                        environment=spec.expected_env,
                        interrupted=False,
                        interrupt_id=None,
                        has_response_schema=False,
                        decision_type="auto_approved",
                        decision_label="auto_approved",
                        tool_output=_extract_last_tool_output(result["messages"], last_ai_text),
                    )
                )
                continue

            # 循环处理当前轮次可能产生的全部 per_call 中断（含同轮多工具或驳回后重试）
            while result.get("__interrupt__"):
                pending = list(result["__interrupt__"])
                resume_map: dict[str, dict[str, Any]] = {}
                batch_meta: list[tuple[str, dict[str, Any], bool, dict[str, Any]]] = []
                for intr in pending:
                    intr_value: dict[str, Any] = dict(intr.value)
                    has_schema = intr.response_schema is not None
                    decision_payload = (
                        decision_provider(intr_value, intr.response_schema)
                        if decision_provider is not None
                        else (spec.scripted_decision or {"type": "reject", "message": "未提供决策"})
                    )
                    resume_map[str(intr.id)] = decision_payload
                    batch_meta.append((str(intr.id), intr_value, has_schema, decision_payload))

                result = agent.invoke(Command(resume=resume_map), turn_cfg)
                last_ai_text = str(result["messages"][-1].content)
                tool_out = _extract_last_tool_output(result["messages"], last_ai_text)
                for intr_id, intr_value, has_schema, decision_payload in batch_meta:
                    orig_args = dict(intr_value.get("args", {}))
                    records.append(
                        MiddlewareToolRecord(
                            turn_label=spec.turn_label,
                            tool_name=str(intr_value.get("name", "apply_release_change")),
                            environment=str(orig_args.get("environment", spec.expected_env)),
                            interrupted=True,
                            interrupt_id=intr_id,
                            has_response_schema=has_schema,
                            decision_type=str(decision_payload.get("type", "unknown")),
                            decision_label=_format_decision_label(decision_payload, orig_args),
                            tool_output=tool_out,
                        )
                    )

    paused_cnt = sum(1 for rec in records if rec.interrupted)
    auto_cnt = sum(1 for rec in records if not rec.interrupted)
    summary = (
        f"对照轨完成 {len(records)} 项门控实证（自动放行 {auto_cnt} 项、"
        f"per_call 暂停 {paused_cnt} 项），最终真实生效变更={applied_log}。"
    )
    return MiddlewareHitlReport(
        thread_id=base_thread,
        storage_backend=backend_name,
        records=records,
        applied_changes=applied_log,
        final_summary=summary,
    )


# endregion middleware-hitl-workflow
