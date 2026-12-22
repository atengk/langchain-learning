"""发布前变更巡检与人工审批 LangGraph 状态机。

串联 3 个巡检工具节点（含可控慢节点与 RetryPolicy 瞬态重试）、LLM 风险研判节点、
原生 `interrupt` 审批门控节点与审批后签发节点，供 Arize Phoenix 火焰图与 Langfuse v5
跨中断单 Trace 串联实证。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, RetryPolicy, interrupt

from lab_14_observability_tracing.schemas import ReleaseAuditState
from lab_14_observability_tracing.tools import (
    CanaryProbeTracker,
    TransientCanaryError,
    create_release_audit_tools,
)


# region lab14-graph
def build_release_audit_graph(
    *,
    model: BaseChatModel,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    slow_delay_ms: float = 250.0,
    canary_fail_times: int = 1,
) -> tuple[Any, CanaryProbeTracker]:
    """构建“发布前变更巡检与人工审批”LangGraph `StateGraph`。

    Args:
        model: 经公共模型工厂获取或测试注入的对话模型。
        checkpointer: 经公共存储工厂获取的检查点持久化器（支撑 `interrupt` 暂停与恢复）。
        slow_delay_ms: 慢诊断工具 `profile_db_migration_lock` 的可控延迟（毫秒）。
        canary_fail_times: `probe_canary_health` 触发受控瞬态故障的次数（默认 1 次）。

    Returns:
        `(compiled_graph, tracker)` 二元组。
    """
    check_manifest_tool, profile_migration_tool, probe_canary_tool, tracker = (
        create_release_audit_tools(
            slow_delay_ms=slow_delay_ms,
            canary_fail_times=canary_fail_times,
        )
    )

    def inspect_manifest(state: ReleaseAuditState) -> dict[str, Any]:
        raw = check_manifest_tool.invoke({"service": state["service"], "version": state["version"]})
        return {"manifest_report": json.loads(str(raw))}

    def profile_migration(state: ReleaseAuditState) -> dict[str, Any]:
        raw = profile_migration_tool.invoke(
            {"service": state["service"], "version": state["version"]}
        )
        return {"migration_profile": json.loads(str(raw))}

    def probe_canary(state: ReleaseAuditState) -> dict[str, Any]:
        raw = probe_canary_tool.invoke({"service": state["service"], "version": state["version"]})
        return {"canary_probe": json.loads(str(raw))}

    def synthesize_audit(state: ReleaseAuditState) -> dict[str, Any]:
        prompt = (
            f"服务：{state['service']} 版本：{state['version']}\n"
            f"变更说明：{state['change_summary']}\n"
            f"制品核查：{json.dumps(state['manifest_report'], ensure_ascii=False)}\n"
            f"慢查询/锁表画像：{json.dumps(state['migration_profile'], ensure_ascii=False)}\n"
            f"金丝雀探针：{json.dumps(state['canary_probe'], ensure_ascii=False)}\n"
            "请用 2 句精炼中文输出发布前风险研判与审批建议（突出慢节点风险与重试状态）。"
        )
        reply = model.invoke(
            [
                SystemMessage(
                    content="你是资深 SRE 发布审计专家，仅依据工具实测结果给出客观结论。"
                ),
                HumanMessage(content=prompt),
            ]
        )
        return {"audit_summary": str(reply.content).strip()}

    def approval_gate(state: ReleaseAuditState) -> Command[Literal["issue_release", "__end__"]]:
        decision = interrupt(
            {
                "service": state["service"],
                "version": state["version"],
                "migration_ms": state["migration_profile"].get("measured_ms", 0.0),
                "canary_retries": state["canary_probe"].get("retries", 0),
                "audit_summary": state["audit_summary"],
            }
        )
        decision_map = decision if isinstance(decision, dict) else {"action": str(decision)}
        action = str(decision_map.get("action", "reject")).strip().lower()
        reviewer = str(decision_map.get("reviewer", "sre-reviewer")).strip() or "sre-reviewer"
        note = str(decision_map.get("note", "")).strip()

        if action == "approve":
            return Command(
                goto="issue_release",
                update={
                    "approval_action": "approve",
                    "approval_reviewer": reviewer,
                    "approval_note": note,
                },
            )

        return Command(
            goto=END,
            update={
                "approval_action": "reject",
                "approval_reviewer": reviewer,
                "approval_note": note,
                "release_status": "rejected",
                "release_bulletin": (
                    f"发布已由 {reviewer} 驳回：{state['service']} {state['version']}"
                    + (f"（原因：{note}）" if note else "")
                ),
            },
        )

    def issue_release(state: ReleaseAuditState) -> dict[str, Any]:
        prompt = (
            f"审批人 {state.get('approval_reviewer', 'sre-lead')} 已批准 "
            f"{state['service']} {state['version']} 发布。\n"
            f"审批意见：{state.get('approval_note', '同意低峰发布')}\n"
            f"前置审计摘要：{state['audit_summary']}\n"
            "请用 2 句精炼中文生成正式发布签发通告。"
        )
        reply = model.invoke(
            [
                SystemMessage(content="你是生产变更发布协调员，负责生成简洁规范的发布签发通告。"),
                HumanMessage(content=prompt),
            ]
        )
        return {
            "release_status": "released",
            "release_bulletin": str(reply.content).strip(),
        }

    canary_retry_policy = RetryPolicy(
        max_attempts=max(2, canary_fail_times + 1),
        initial_interval=0.01,
        backoff_factor=1.0,
        jitter=False,
        retry_on=TransientCanaryError,
    )

    builder = StateGraph(ReleaseAuditState)
    builder.add_node("inspect_manifest", inspect_manifest)
    builder.add_node("profile_migration", profile_migration)
    builder.add_node("probe_canary", probe_canary, retry_policy=canary_retry_policy)
    builder.add_node("synthesize_audit", synthesize_audit)
    builder.add_node("approval_gate", approval_gate)
    builder.add_node("issue_release", issue_release)

    builder.add_edge(START, "inspect_manifest")
    builder.add_edge("inspect_manifest", "profile_migration")
    builder.add_edge("profile_migration", "probe_canary")
    builder.add_edge("probe_canary", "synthesize_audit")
    builder.add_edge("synthesize_audit", "approval_gate")
    builder.add_edge("issue_release", END)

    return builder.compile(checkpointer=checkpointer), tracker


# endregion lab14-graph
