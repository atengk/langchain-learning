"""双后端可观测慢节点诊断编排与 OTel 内存 Span 归因分析。

通过公共 `open_checkpointer` 与 `open_observability` 串联：
1. 以同一 `thread_id` 分两轮执行巡检（暂停于 `interrupt`）与审批恢复（`Command(resume=...)`），
   两轮均经 `session.build_langchain_config(thread_id=...)` 透传确定性 32 位十六进制 `trace_id`；
2. 对 OpenInference 捕获的 Span 树统计各节点耗时分布、慢节点 TOP 排名与工具重试；
3. 对 OpenInference 与 Langfuse 双侧导出的 Span 属性及事件执行零泄露脱敏核验。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from opentelemetry.sdk.trace import ReadableSpan

from lab_14_observability_tracing.graph import build_release_audit_graph
from lab_14_observability_tracing.schemas import (
    ModelTier,
    ReleaseChangeRequest,
    SpanTimingEntry,
    TraceDiagnosisReport,
)
from lab_14_observability_tracing.tools import KNOWN_AUDIT_TOOL_NAMES
from langchain_learning import (
    ObservabilitySession,
    Settings,
    get_chat_model,
    get_settings,
    open_checkpointer,
    open_observability,
)

_LEAF_SPAN_KINDS = frozenset({"TOOL", "LLM"})


@dataclass(frozen=True)
class _RawSpanMetric:
    name: str
    span_kind: str
    duration_ms: float
    status: str
    has_parent: bool


# region lab14-span-analysis
def _span_duration_ms(span: ReadableSpan) -> float:
    """将 OTel Span 的纳秒起止时间戳换算为毫秒耗时。"""
    if span.start_time is None or span.end_time is None:
        return 0.0
    return round(max(0.0, (span.end_time - span.start_time) / 1_000_000.0), 2)


def _extract_span_text(spans: Sequence[ReadableSpan]) -> str:
    """拼接一批 Span 全部属性与事件文本，用于自动化脱敏零泄露核验。"""
    chunks: list[str] = []
    for span in spans:
        for key, val in (span.attributes or {}).items():
            chunks.append(f"{key}={val}")
        for event in span.events:
            for ekey, eval_ in (event.attributes or {}).items():
                chunks.append(f"{ekey}={eval_}")
    return "\n".join(chunks)


def _extract_trace_ids(spans: Sequence[ReadableSpan]) -> list[str]:
    """提取一批 Span 去重排序后的 32 位十六进制 `trace_id` 列表。"""
    return sorted({format(s.context.trace_id, "032x") for s in spans if s.context is not None})


def analyze_captured_spans(
    oi_spans: Sequence[ReadableSpan],
    lf_spans: Sequence[ReadableSpan],
    *,
    secrets_to_verify: Sequence[str] = (),
) -> tuple[list[SpanTimingEntry], list[SpanTimingEntry], str, bool]:
    """从捕获的 OpenInference 与 Langfuse Span 中提炼耗时分布、慢工具归因与脱敏结论。

    Returns:
        `(all_timings, top_slow_nodes, slowest_tool_name, redaction_verified)` 四元组。
    """
    metrics = [
        _RawSpanMetric(
            name=span.name,
            span_kind=str((span.attributes or {}).get("openinference.span.kind", "CHAIN")).upper(),
            duration_ms=_span_duration_ms(span),
            status=span.status.status_code.name,
            has_parent=span.parent is not None,
        )
        for span in oi_spans
    ]

    # 以叶子操作（TOOL / LLM）总耗时为分母计算占比，避免父容器节点重复计入放大分母
    leaf_metrics = [
        item
        for item in metrics
        if item.span_kind in _LEAF_SPAN_KINDS or item.name in KNOWN_AUDIT_TOOL_NAMES
    ]
    total_leaf_ms = sum(item.duration_ms for item in leaf_metrics)
    denominator_ms = (
        total_leaf_ms
        if total_leaf_ms > 0
        else max((item.duration_ms for item in metrics), default=1.0)
    )

    all_timings = [
        SpanTimingEntry(
            name=item.name,
            span_kind=item.span_kind,
            duration_ms=item.duration_ms,
            share_pct=(
                round((item.duration_ms / denominator_ms) * 100.0, 1) if denominator_ms > 0 else 0.0
            ),
            status=item.status,
            has_parent=item.has_parent,
        )
        for item in metrics
    ]

    leaf_timings = [
        entry
        for entry in all_timings
        if entry.span_kind in _LEAF_SPAN_KINDS or entry.name in KNOWN_AUDIT_TOOL_NAMES
    ]
    ranked = sorted(leaf_timings or all_timings, key=lambda e: e.duration_ms, reverse=True)
    top_slow_nodes = ranked[:5]

    tool_timings = [
        entry
        for entry in all_timings
        if entry.span_kind == "TOOL" or entry.name in KNOWN_AUDIT_TOOL_NAMES
    ]
    slowest_tool_name = (
        max(tool_timings, key=lambda e: e.duration_ms).name
        if tool_timings
        else (top_slow_nodes[0].name if top_slow_nodes else "unknown")
    )

    clean_secrets = [s.strip() for s in secrets_to_verify if s and len(s.strip()) >= 4]
    if clean_secrets:
        # 存在待核验敏感词但双侧均未捕获任何 Span 时不能空真放行
        combined_blob = _extract_span_text(oi_spans) + "\n" + _extract_span_text(lf_spans)
        redaction_verified = bool(oi_spans or lf_spans) and all(
            secret not in combined_blob for secret in clean_secrets
        )
    else:
        redaction_verified = bool(oi_spans or lf_spans)
    return all_timings, top_slow_nodes, slowest_tool_name, redaction_verified


# endregion lab14-span-analysis


# region lab14-diagnosis
def run_observability_diagnosis(
    request: ReleaseChangeRequest,
    *,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
    session: ObservabilitySession | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    db_path: str | Path | None = None,
    thread_id: str | None = None,
    slow_delay_ms: float = 250.0,
    canary_fail_times: int = 1,
    approval_decision: Mapping[str, Any] | None = None,
    capture_in_memory: bool = True,
    export_remote: bool = True,
    probe_secrets: Sequence[str] = (),
    service_name: str = "lab-14-release-audit",
) -> TraceDiagnosisReport:
    """运行完整的“发布前变更巡检 → 审批中断 → 恢复签发”并输出双后端诊断报告。

    Args:
        request: 发布变更巡检请求。
        model: 可选自定义对话模型（离线测试注入 `ScriptedToolChatModel`）。
        tier: 未传入 `model` 时从公共模型工厂请求的档位（`fast` / `smart`）。
        settings: 可选环境配置快照。
        session: 可选外部传入的 `ObservabilitySession`；缺省时由本函数自动托管上下文生命周期。
        checkpointer: 可选检查点实例；缺省时由 `open_checkpointer` 按环境契约自动托管。
        db_path: 本地 SQLite 覆盖路径（如 `":memory:"`）。
        thread_id: 业务线程 ID；同时作为 Langfuse 跨中断确定性 `trace_id` 种子。
        slow_delay_ms: 慢诊断工具 `profile_db_migration_lock` 注入延迟（毫秒）。
        canary_fail_times: 金丝雀探针受控瞬态失败次数。
        approval_decision: 恢复审批的决策载荷，默认模拟 SRE 负责人批准。
        capture_in_memory: 自托管观测上下文时是否开启内存 Span 捕获。
        export_remote: 是否启用远端 Phoenix / Langfuse 上报（外传纯离线 session 时应置 False）。
        probe_secrets: 额外需要验证未泄露进导出 Span 的敏感词列表。
        service_name: 上报到 OTel `service.name` 的服务标识。

    Returns:
        包含慢节点 TOP 排名、工具重试、跨中断 `trace_id` 一致性与脱敏校验状态的强类型报告。
    """
    cfg = settings or get_settings()
    resolved_thread_id = (thread_id or f"lab14-{request.service}-{uuid.uuid4().hex[:8]}").strip()
    decision_payload = dict(
        approval_decision
        or {
            "action": "approve",
            "reviewer": "sre-lead",
            "note": "DDL 锁表已在维护窗口内评估可控，批准放行上线",
        }
    )

    with ExitStack() as stack:
        chat_model = model if model is not None else get_chat_model(tier, settings=cfg)
        cp = (
            checkpointer
            if checkpointer is not None
            else stack.enter_context(open_checkpointer(settings=cfg, db_path=db_path))
        )
        obs_session = (
            session
            if session is not None
            else stack.enter_context(
                open_observability(
                    settings=cfg,
                    service_name=service_name,
                    capture_in_memory=capture_in_memory,
                    export_remote=export_remote,
                )
            )
        )

        graph, tracker = build_release_audit_graph(
            model=chat_model,
            checkpointer=cp,
            slow_delay_ms=slow_delay_ms,
            canary_fail_times=canary_fail_times,
        )

        expected_trace_id = obs_session.create_trace_id(resolved_thread_id)
        oi_start = len(obs_session.get_openinference_spans())
        lf_start = len(obs_session.get_langfuse_spans())

        # 第 1 轮：执行 3 个巡检工具与风险研判，停在原生 interrupt 审批门控
        round1_config = obs_session.build_langchain_config(
            thread_id=resolved_thread_id,
            run_name="release-audit-precheck",
            tags=["lab-14", "precheck", request.service],
            metadata={
                "phase": "precheck",
                "service": request.service,
                "version": request.version,
            },
        )
        paused = graph.invoke(
            {
                "service": request.service,
                "version": request.version,
                "change_summary": request.change_summary,
                "operator": request.operator,
            },
            config=round1_config,
        )
        if "__interrupt__" not in paused:
            raise RuntimeError("发布巡检图未按预期在 approval_gate 触发人工介入中断。")

        obs_session.flush()
        lf_after_round1 = obs_session.get_langfuse_spans()
        round1_tids = _extract_trace_ids(lf_after_round1[lf_start:])

        # 第 2 轮：以同一 thread_id + Command(resume=...) 恢复直至签发完成
        lf_mid = len(lf_after_round1)
        round2_config = obs_session.build_langchain_config(
            thread_id=resolved_thread_id,
            run_name="release-audit-resume",
            tags=["lab-14", "resume", request.service],
            metadata={
                "phase": "resume",
                "service": request.service,
                "version": request.version,
            },
        )
        final_state = graph.invoke(Command(resume=decision_payload), config=round2_config)
        obs_session.flush()

        all_oi_spans = obs_session.get_openinference_spans()[oi_start:]
        all_lf_spans = obs_session.get_langfuse_spans()[lf_start:]
        round2_tids = _extract_trace_ids(obs_session.get_langfuse_spans()[lf_mid:])

        span_timings, top_slow_nodes, slowest_tool_name, redaction_verified = (
            analyze_captured_spans(
                all_oi_spans,
                all_lf_spans,
                secrets_to_verify=(*probe_secrets, *cfg.collect_secret_values()),
            )
        )

        cross_interrupt_unified = bool(
            round1_tids
            and round2_tids
            and round1_tids == [expected_trace_id]
            and round2_tids == [expected_trace_id]
        )

        return TraceDiagnosisReport(
            service=request.service,
            version=request.version,
            thread_id=resolved_thread_id,
            status=final_state["release_status"],
            langfuse_trace_id=expected_trace_id,
            round1_langfuse_trace_ids=round1_tids,
            round2_langfuse_trace_ids=round2_tids,
            cross_interrupt_trace_unified=cross_interrupt_unified,
            openinference_span_count=len(all_oi_spans),
            langfuse_span_count=len(all_lf_spans),
            span_timings=span_timings,
            top_slow_nodes=top_slow_nodes,
            slowest_tool_name=slowest_tool_name,
            canary_attempts=tracker.canary_attempts,
            canary_retries=tracker.canary_retries,
            redaction_verified=redaction_verified,
            audit_summary=str(final_state.get("audit_summary", "")),
            release_bulletin=str(final_state.get("release_bulletin", "")),
            phoenix_exported=bool(
                export_remote
                and obs_session.openinference_enabled
                and obs_session.config.phoenix_enabled
            ),
            langfuse_exported=bool(
                export_remote
                and obs_session.langfuse_enabled
                and obs_session.config.langfuse_enabled
            ),
        )


# endregion lab14-diagnosis
