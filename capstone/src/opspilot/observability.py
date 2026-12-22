"""OpsPilot 双隔离观测上下文（Observability Context）跨中断串联与 Span 脱敏核验。

遵循 ADR-0004 与 ADR-0005 契约：
- 统一为 Rich CLI 与 FastAPI 两段式 SSE 网关构造携带确定性 32 位十六进制 Langfuse
  `trace_id`（`seed=thread_id`）的 `RunnableConfig`，将首段排查与审批恢复续流自动归并为单条 Trace；
- 提供面向 `InMemorySpanExporter` 的双后端 Span 归因分析器：汇总 OpenInference 耗时最慢节点、
  核验 Langfuse 单 `trace_id` 一致性，并对双侧所有属性及事件执行零凭据泄露脱敏断言。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from opentelemetry.sdk.trace import ReadableSpan
from pydantic import BaseModel, Field

from langchain_learning import ObservabilitySession

if TYPE_CHECKING:
    from opspilot.runtime import OpsPilotRuntime


# region opspilot-observability
class SpanTimingEntry(BaseModel):
    """单个 OpenInference Span 的耗时归因条目。"""

    name: str
    span_kind: str
    duration_ms: float = Field(ge=0.0)
    share_pct: float = Field(ge=0.0)
    status: str


class TraceAuditSummary(BaseModel):
    """跨中断双后端（OpenInference + Langfuse v5）追踪串联与脱敏审计汇总。"""

    thread_id: str
    expected_trace_id: str
    openinference_span_count: int = Field(ge=0)
    langfuse_span_count: int = Field(ge=0)
    langfuse_trace_ids: list[str] = Field(default_factory=list)
    single_trace_verified: bool
    redaction_verified: bool
    top_slow_spans: list[SpanTimingEntry] = Field(default_factory=list)


def build_opspilot_run_config(
    runtime: OpsPilotRuntime,
    *,
    thread_id: str,
    phase: str,
    tenant_id: str = "default",
    request_id: str | None = None,
    service: str | None = None,
    extra_tags: Sequence[str] = (),
) -> dict[str, Any]:
    """构建绑定线程检查点与跨中断确定性 `trace_id` 的 LangGraph `RunnableConfig`。"""
    metadata: dict[str, Any] = {
        "component": "opspilot",
        "phase": phase,
        "tenant_id": tenant_id,
    }
    if request_id:
        metadata["request_id"] = request_id
    if service:
        metadata["service"] = service

    tags = ["opspilot", f"phase:{phase}", f"tenant:{tenant_id}", *extra_tags]
    if service:
        tags.append(f"service:{service}")

    run_name = f"opspilot_{phase}"
    if runtime.observability is not None:
        return runtime.observability.build_langchain_config(
            thread_id=thread_id,
            run_name=run_name,
            metadata=metadata,
            tags=tags,
        )
    return {
        "configurable": {"thread_id": thread_id},
        "run_name": run_name,
        "metadata": metadata,
        "tags": tags,
    }


def _span_duration_ms(span: ReadableSpan) -> float:
    if span.start_time is None or span.end_time is None:
        return 0.0
    return round(max(0.0, (span.end_time - span.start_time) / 1_000_000.0), 2)


def _extract_span_text(spans: Sequence[ReadableSpan]) -> str:
    chunks: list[str] = []
    for span in spans:
        for key, val in (span.attributes or {}).items():
            chunks.append(f"{key}={val}")
        for event in span.events:
            for ekey, eval_ in (event.attributes or {}).items():
                chunks.append(f"{ekey}={eval_}")
    return "\n".join(chunks)


def summarize_captured_traces(
    session: ObservabilitySession,
    *,
    thread_id: str,
    secrets_to_verify: Sequence[str] = (),
) -> TraceAuditSummary:
    """冲刷双侧内存 Span 并核验跨中断单 Trace 归并、慢节点耗时排名与脱敏零泄露。"""
    oi_spans = session.get_openinference_spans()
    lf_spans = session.get_langfuse_spans()

    expected_trace_id = session.create_trace_id(thread_id)
    lf_trace_ids = sorted(
        {format(sp.context.trace_id, "032x") for sp in lf_spans if sp.context is not None}
    )
    single_trace_verified = bool(lf_trace_ids) and lf_trace_ids == [expected_trace_id]

    raw_entries = [
        (
            sp.name,
            str((sp.attributes or {}).get("openinference.span.kind", "CHAIN")).upper(),
            _span_duration_ms(sp),
            sp.status.status_code.name,
        )
        for sp in oi_spans
    ]
    leaf_entries = [item for item in raw_entries if item[1] in {"TOOL", "LLM"}]
    denom = sum(item[2] for item in leaf_entries) or max(
        (item[2] for item in raw_entries),
        default=1.0,
    )
    ranked = sorted(leaf_entries or raw_entries, key=lambda x: x[2], reverse=True)[:5]
    top_slow = [
        SpanTimingEntry(
            name=name,
            span_kind=kind,
            duration_ms=dur,
            share_pct=round((dur / denom) * 100.0, 1) if denom > 0 else 0.0,
            status=status,
        )
        for name, kind, dur, status in ranked
    ]

    clean_secrets = [s.strip() for s in secrets_to_verify if s and len(s.strip()) >= 4]
    if clean_secrets:
        blob = _extract_span_text(oi_spans) + "\n" + _extract_span_text(lf_spans)
        redaction_verified = bool(oi_spans and lf_spans) and all(
            secret not in blob for secret in clean_secrets
        )
    else:
        redaction_verified = bool(oi_spans or lf_spans)

    return TraceAuditSummary(
        thread_id=thread_id,
        expected_trace_id=expected_trace_id,
        openinference_span_count=len(oi_spans),
        langfuse_span_count=len(lf_spans),
        langfuse_trace_ids=lf_trace_ids,
        single_trace_verified=single_trace_verified,
        redaction_verified=redaction_verified,
        top_slow_spans=top_slow,
    )


# endregion opspilot-observability
