"""OpsPilot 双状态隔离专家编译子图（遥测调查 MCP+Middleware / 处置手册 Agentic RAG）。

遵循 ADR-0005 与 Lab 02 / Lab 09 / Lab 12 最佳实践：
- 两个专家子图各自持有完全独立的私有状态（`TelemetrySubgraphState`、`RunbookSubgraphState`），
  在被主图通过 `Send` 并行调度后，仅向父图投影强类型精简结论（`TelemetryFinding`、
  `RunbookEvidence`），杜绝冗长原始工具日志与检索草稿污染主图上下文；
- `telemetry_investigator` 基于 LangChain 1.7 `create_agent` + 内置 `langchain[mcp]` 纯异步工具 +
  `ToolCallLimitMiddleware` 熔断 + 异步日志脱敏中间件；
- `runbook_researcher` 基于公共 `MilvusVectorKnowledgeBase` 异步混合精排 + 自反思相关性评判
  （至多 1 次查询改写重试，证据不足时诚实输出 `grounded=False`）。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, TypedDict

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    ToolCallLimitMiddleware,
    ToolCallRequest,
)
from langchain_core.documents import BaseDocumentCompressor, Document
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, Field

from langchain_learning import (
    MilvusVectorKnowledgeBase,
    Settings,
    get_chat_model,
    get_settings,
    redact_text,
)
from opspilot.knowledge import asearch_ops_knowledge_base
from opspilot.schemas import (
    ChangeAction,
    IncidentAlert,
    RunbookCitation,
    RunbookEvidence,
    TelemetryFinding,
)

TELEMETRY_PRIVATE_KEYS: tuple[str, ...] = (
    "telemetry_private_messages",
    "raw_tool_logs",
    "tool_calls_executed",
    "tool_limit_hit",
    "middleware_events",
)
RUNBOOK_PRIVATE_KEYS: tuple[str, ...] = (
    "current_query",
    "tried_queries",
    "rewrite_count",
    "max_rewrites",
    "raw_candidate_docs",
    "grade_feedback",
)

_TELEMETRY_AGENT_PROMPT = (
    "你是 OpsPilot 只读遥测调查专家。请调用可用的 `telemetry_*` 工具核查目标微服务的实时健康、"
    "核心指标、近期错误日志与近期发布流水；严禁编造任何未从工具返回的指标数值或版本号。"
    "完成必要调查后，用简洁中文要点总结核心运行态事实。"
)

_TELEMETRY_SUMMARY_PROMPT = (
    "你是严谨的 SRE 遥测归并专家。请严格依据提供的【脱敏遥测工具轨迹】输出强类型 "
    "`TelemetryFinding`：health_status 只能为 healthy/degraded/critical，"
    "所有数值、版本号与错误码必须与遥测证据完全一致；summary 控制在 60 字以内精炼中文。"
)

_RUNBOOK_GRADE_PROMPT = (
    "你是严格的生产故障处置手册审计员。请审查【Milvus 混合精排候选片段】是否直接支撑当前告警：\n"
    "1. 仅当片段明确包含针对当前具体错误码或现象的可执行受控变更动作"
    "（且 recommended_action 非空）时标 relevant=true；\n"
    "2. 若片段仅命中通用人工升级规范、仅词面相似，或未涵盖当前未知异常"
    "（如时钟漂移、未知第三方证书错配），必须严格标 relevant=false 且 "
    "recommended_action=None，并在 gap_note 中指出缺失线索，严禁编造动作；\n"
    "3. recommended_action 仅允许 rollback_release / scale_replicas / update_pool_config / "
    "drain_canary 或 None；summary 控制在 60 字以内精炼中文。"
)

MIN_GROUNDED_CONFIDENCE = 0.5

_RUNBOOK_REWRITE_PROMPT = (
    "你是检索查询改写专家。上一轮 Milvus 混合检索未命中足够相关的运维处置条款。\n"
    "请结合告警现象、目标服务、已尝试查询和缺失线索，生成一条更精准的中英双语运维检索词"
    "（优先补充标准错误码、动作名或架构术语，避免与历史查询重复）。"
)


class RunbookGradeDecision(BaseModel):
    """处置手册调研子图自反思相关性评分结构化输出。"""

    relevant: bool = Field(description="当前候选 Runbook 片段是否足以直接支撑处置决策")
    confidence: float = Field(ge=0.0, le=1.0, description="证据可信度评分（0–1）")
    gap_note: str = Field(default="", description="当 relevant=False 时缺失的证据线索说明")
    recommended_action: ChangeAction | None = Field(
        default=None,
        description="命中权威依据时推荐的受控白名单动作；否则为 None",
    )
    key_steps: list[str] = Field(default_factory=list, description="从依据中提炼的关键处置步骤")
    summary: str = Field(min_length=4, description="简洁中文证据结论")


class RunbookQueryRewrite(BaseModel):
    """处置手册调研子图受限二次检索的查询改写输出。"""

    rewritten_query: str = Field(min_length=4, description="优化后的专业运维检索词")
    reason: str = Field(default="", description="改写思路说明")


# region telemetry-subgraph
class TelemetrySubgraphState(TypedDict, total=False):
    """遥测调查编译子图私有状态（绝不允许泄露至父图状态）。"""

    alert: dict[str, Any]
    focus: list[str]
    telemetry_private_messages: list[str]
    raw_tool_logs: list[str]
    tool_calls_executed: int
    tool_limit_hit: bool
    middleware_events: list[str]
    telemetry_finding: dict[str, Any]


def _redact_recursive(value: Any, *, settings: Settings) -> Any:
    """递归脱敏任意字符串、列表或字典（同时覆盖 ToolMessage.content 与 artifact）。"""
    if isinstance(value, str):
        return redact_text(value, settings=settings)
    if isinstance(value, list):
        return [_redact_recursive(item, settings=settings) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_recursive(item, settings=settings) for item in value)
    if isinstance(value, dict):
        return {k: _redact_recursive(v, settings=settings) for k, v in value.items()}
    return value


class TelemetryRedactionMiddleware(AgentMiddleware[Any, Any]):
    """自定义异步/同步兼容护栏中间件：递归脱敏工具 content 与 artifact 并计数。"""

    def __init__(self, *, settings: Settings) -> None:
        super().__init__()
        self._settings = settings
        self.executed_calls = 0
        self.events: list[str] = []

    def _sanitize_result(self, result: Any, tool_name: str) -> Any:
        if isinstance(result, ToolMessage):
            cleaned_content = _redact_recursive(result.content, settings=self._settings)
            cleaned_artifact = (
                _redact_recursive(result.artifact, settings=self._settings)
                if result.artifact is not None
                else None
            )
            self.events.append(f"redacted:{tool_name}")
            return result.model_copy(
                update={"content": cleaned_content, "artifact": cleaned_artifact}
            )
        return result

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Any],
    ) -> Any:
        tool_name = str(request.tool_call.get("name", "unknown"))
        self.executed_calls += 1
        result = handler(request)
        return self._sanitize_result(result, tool_name)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[Any]],
    ) -> Any:
        tool_name = str(request.tool_call.get("name", "unknown"))
        self.executed_calls += 1
        result = await handler(request)
        return self._sanitize_result(result, tool_name)


def _stringify_message_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            str(item.get("text", item)) if isinstance(item, dict) else str(item) for item in content
        ]
        return "\n".join(part.strip() for part in parts if part.strip())
    return str(content).strip()


def build_telemetry_investigator_subgraph(
    *,
    telemetry_tools: Sequence[BaseTool],
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
    tool_call_limit: int = 5,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建状态隔离的遥测调查编译子图（`collect_telemetry -> summarize_telemetry`）。"""
    cfg = settings or get_settings()
    active_model = model or get_chat_model(tier="fast", thinking=False, settings=cfg)
    summarizer = active_model.with_structured_output(TelemetryFinding)
    tools_list = list(telemetry_tools)

    async def collect_telemetry(state: TelemetrySubgraphState) -> dict[str, Any]:
        """节点 1：经 create_agent + 熔断/脱敏护栏异步调用只读遥测 MCP 工具。"""
        alert = IncidentAlert.model_validate(state["alert"])
        focus_items = list(state.get("focus") or [])
        redaction_mw = TelemetryRedactionMiddleware(settings=cfg)
        limit_mw = ToolCallLimitMiddleware(
            run_limit=tool_call_limit,
            exit_behavior="continue",
        )
        agent = create_agent(
            model=active_model,
            tools=tools_list,
            system_prompt=_TELEMETRY_AGENT_PROMPT,
            middleware=[limit_mw, redaction_mw],
            name="opspilot_telemetry_agent",
        )
        focus_text = "；".join(focus_items) if focus_items else "健康状态、指标、错误日志与发布流水"
        prompt = (
            f"告警编号：{alert.incident_id}\n"
            f"目标微服务：{alert.service}（级别：{alert.severity}）\n"
            f"告警摘要：{alert.alert_summary}\n"
            f"重点排查方向：{focus_text}\n"
            "请调用只读遥测工具采集实时证据并给出简明事实汇总。"
        )
        result = await agent.ainvoke({"messages": [HumanMessage(content=prompt)]})
        raw_messages: list[BaseMessage] = list(result.get("messages", []))

        private_transcript: list[str] = []
        raw_logs: list[str] = []
        limit_hit = False
        for msg in raw_messages:
            text = redact_text(_stringify_message_content(msg.content), settings=cfg)
            if isinstance(msg, ToolMessage):
                if "Tool call limit" in text or "limit exceeded" in text.lower():
                    limit_hit = True
                raw_logs.append(f"[{msg.name or 'tool'} status={msg.status}] {text}")
                private_transcript.append(f"tool:{msg.name}:{text[:160]}")
            elif isinstance(msg, AIMessage):
                if text:
                    private_transcript.append(f"ai:{text[:200]}")
            elif text:
                private_transcript.append(f"human:{text[:120]}")

        return {
            "telemetry_private_messages": private_transcript,
            "raw_tool_logs": raw_logs,
            "tool_calls_executed": redaction_mw.executed_calls,
            "tool_limit_hit": limit_hit,
            "middleware_events": list(redaction_mw.events),
        }

    async def summarize_telemetry(state: TelemetrySubgraphState) -> dict[str, Any]:
        """节点 2：将私有遥测日志收敛为强类型精简 `TelemetryFinding` 供父图消费。"""
        alert = IncidentAlert.model_validate(state["alert"])
        evidence_lines = list(state.get("raw_tool_logs") or [])
        transcript_lines = list(state.get("telemetry_private_messages") or [])
        evidence_block = "\n".join(evidence_lines or transcript_lines or ["（无额外遥测工具返回）"])

        raw_finding = await summarizer.ainvoke(
            [
                SystemMessage(content=_TELEMETRY_SUMMARY_PROMPT),
                HumanMessage(
                    content=(
                        f"目标服务：{alert.service}\n"
                        f"告警摘要：{alert.alert_summary}\n\n"
                        f"【脱敏遥测工具轨迹】\n{evidence_block}"
                    )
                ),
            ]
        )
        finding = (
            raw_finding
            if isinstance(raw_finding, TelemetryFinding)
            else TelemetryFinding.model_validate(raw_finding)
        )
        # 强制对齐目标服务 ID，防止模型幻觉漂移至其他服务
        if finding.service != alert.service:
            finding = finding.model_copy(update={"service": alert.service})
        return {"telemetry_finding": finding.model_dump(mode="json")}

    builder = StateGraph(TelemetrySubgraphState)
    builder.add_node("collect_telemetry", collect_telemetry)
    builder.add_node("summarize_telemetry", summarize_telemetry)
    builder.add_edge(START, "collect_telemetry")
    builder.add_edge("collect_telemetry", "summarize_telemetry")
    builder.add_edge("summarize_telemetry", END)
    return builder.compile()


# endregion telemetry-subgraph


# region runbook-subgraph
class RunbookSubgraphState(TypedDict, total=False):
    """处置手册调研编译子图私有状态（含改写计数与候选片段，严禁泄漏给父图）。"""

    alert: dict[str, Any]
    focus: list[str]
    current_query: str
    tried_queries: list[str]
    rewrite_count: int
    max_rewrites: int
    raw_candidate_docs: list[dict[str, Any]]
    grade_feedback: dict[str, Any]
    runbook_evidence: dict[str, Any]


def _serialize_candidate_docs(
    docs: Sequence[Document],
    citations: Sequence[RunbookCitation],
) -> list[dict[str, Any]]:
    serialized: list[dict[str, Any]] = []
    for doc, cite in zip(docs, citations, strict=False):
        serialized.append(
            {
                "doc_id": cite.doc_id,
                "section": cite.section,
                "doc_type": cite.doc_type,
                "score": cite.score,
                "service": str(doc.metadata.get("service", "")),
                "content": doc.page_content.strip(),
            }
        )
    return serialized


def build_runbook_researcher_subgraph(
    *,
    knowledge_base: MilvusVectorKnowledgeBase,
    reranker: BaseDocumentCompressor,
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
    max_rewrites: int = 1,
    coarse_top_k: int = 8,
    rerank_top_n: int = 3,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """构建自反思 Agentic RAG 处置手册调研编译子图（至多 1 次受限查询改写）。"""
    cfg = settings or get_settings()
    active_model = model or get_chat_model(tier="fast", thinking=False, settings=cfg)
    grader = active_model.with_structured_output(RunbookGradeDecision)
    rewriter = active_model.with_structured_output(RunbookQueryRewrite)

    async def retrieve_runbooks(state: RunbookSubgraphState) -> dict[str, Any]:
        """节点 1：按服务 + 平台规范标量过滤执行 Milvus RRF 混合检索与二阶段精排。"""
        alert = IncidentAlert.model_validate(state["alert"])
        query = (
            state.get("current_query")
            or f"{alert.service} {alert.alert_summary} {' '.join(state.get('focus') or [])}"
        ).strip()
        tried = list(state.get("tried_queries") or [])
        if query not in tried:
            tried.append(query)

        search_res = await asearch_ops_knowledge_base(
            knowledge_base,
            query=query,
            reranker=reranker,
            service=alert.service,
            include_platform=True,
            coarse_top_k=coarse_top_k,
            rerank_top_n=rerank_top_n,
        )
        candidates = _serialize_candidate_docs(search_res.reranked_docs, search_res.citations)
        return {
            "current_query": query,
            "tried_queries": tried,
            "max_rewrites": int(state.get("max_rewrites", max_rewrites)),
            "rewrite_count": int(state.get("rewrite_count", 0)),
            "raw_candidate_docs": candidates,
        }

    async def grade_runbook_relevance(state: RunbookSubgraphState) -> dict[str, Any]:
        """节点 2：模型结构化审查候选证据相关性并判定是否满足处置依据。"""
        alert = IncidentAlert.model_validate(state["alert"])
        candidates = list(state.get("raw_candidate_docs") or [])
        if not candidates:
            decision = RunbookGradeDecision(
                relevant=False,
                confidence=0.0,
                gap_note="Milvus 未召回任何候选文档片段",
                recommended_action=None,
                key_steps=[],
                summary="未检索到相关运维处置手册。",
            )
            return {"grade_feedback": decision.model_dump(mode="json")}

        blocks = [
            f"[{item['doc_id']}#{item['section']}] (type={item['doc_type']}, "
            f"service={item['service']}, score={item['score']})\n{item['content']}"
            for item in candidates
        ]
        raw_grade = await grader.ainvoke(
            [
                SystemMessage(content=_RUNBOOK_GRADE_PROMPT),
                HumanMessage(
                    content=(
                        f"目标服务：{alert.service}（级别：{alert.severity}）\n"
                        f"告警摘要：{alert.alert_summary}\n"
                        f"当前检索词：{state.get('current_query', '')}\n\n"
                        f"【Milvus 混合精排候选片段】\n" + "\n\n".join(blocks)
                    )
                ),
            ]
        )
        decision = (
            raw_grade
            if isinstance(raw_grade, RunbookGradeDecision)
            else RunbookGradeDecision.model_validate(raw_grade)
        )
        return {"grade_feedback": decision.model_dump(mode="json")}

    def _route_after_grade(
        state: RunbookSubgraphState,
    ) -> Literal["rewrite_runbook_query", "finalize_evidence"]:
        grade = RunbookGradeDecision.model_validate(state["grade_feedback"])
        if grade.relevant:
            return "finalize_evidence"
        if int(state.get("rewrite_count", 0)) < int(state.get("max_rewrites", max_rewrites)):
            return "rewrite_runbook_query"
        return "finalize_evidence"

    async def rewrite_runbook_query(state: RunbookSubgraphState) -> dict[str, Any]:
        """节点 3：首轮相关性不足时按缺失线索执行至多 1 次受限查询改写。"""
        alert = IncidentAlert.model_validate(state["alert"])
        grade = RunbookGradeDecision.model_validate(state["grade_feedback"])
        tried = list(state.get("tried_queries") or [])

        raw_rewrite = await rewriter.ainvoke(
            [
                SystemMessage(content=_RUNBOOK_REWRITE_PROMPT),
                HumanMessage(
                    content=(
                        f"目标服务：{alert.service}\n"
                        f"原始告警：{alert.alert_summary}\n"
                        f"已尝试检索词：{'; '.join(tried)}\n"
                        f"上一轮缺失线索：{grade.gap_note or '缺乏精准错误码或标准受控动作词项'}"
                    )
                ),
            ]
        )
        rewritten = (
            raw_rewrite
            if isinstance(raw_rewrite, RunbookQueryRewrite)
            else RunbookQueryRewrite.model_validate(raw_rewrite)
        )
        rewritten_text = rewritten.rewritten_query.strip()
        if not rewritten_text or rewritten_text in tried:
            hint = grade.gap_note.strip() or "runbook remediation"
            rewritten_text = f"{alert.service} {hint} {alert.alert_summary}".strip()
        return {
            "current_query": rewritten_text,
            "rewrite_count": int(state.get("rewrite_count", 0)) + 1,
        }

    async def finalize_evidence(state: RunbookSubgraphState) -> dict[str, Any]:
        """节点 4：将最终校验通过（或诚实标记证据不足）的精简 RunbookEvidence 投影出子图。"""
        alert = IncidentAlert.model_validate(state["alert"])
        grade = RunbookGradeDecision.model_validate(state["grade_feedback"])
        candidates = list(state.get("raw_candidate_docs") or [])

        all_citations = [
            RunbookCitation(
                doc_id=str(item["doc_id"]),
                section=str(item["section"]),
                doc_type=item["doc_type"],
                score=float(item["score"]),
            )
            for item in candidates
        ]
        # 仅保留达到高分门槛的精排引用（至少保留精排首位，过滤尾部长尾噪音片段）
        top_score = max((c.score for c in all_citations), default=0.0)
        filtered_citations = [
            c for idx, c in enumerate(all_citations) if idx == 0 or c.score >= top_score * 0.5
        ]
        is_grounded = (
            grade.relevant
            and grade.recommended_action is not None
            and grade.confidence >= MIN_GROUNDED_CONFIDENCE
            and bool(filtered_citations)
        )
        evidence = RunbookEvidence(
            service=alert.service,
            grounded=is_grounded,
            citations=filtered_citations if is_grounded else [],
            recommended_action=grade.recommended_action if is_grounded else None,
            key_steps=grade.key_steps if is_grounded else [],
            confidence=grade.confidence,
            summary=grade.summary,
        )
        return {"runbook_evidence": evidence.model_dump(mode="json")}

    builder = StateGraph(RunbookSubgraphState)
    builder.add_node("retrieve_runbooks", retrieve_runbooks)
    builder.add_node("grade_runbook_relevance", grade_runbook_relevance)
    builder.add_node("rewrite_runbook_query", rewrite_runbook_query)
    builder.add_node("finalize_evidence", finalize_evidence)

    builder.add_edge(START, "retrieve_runbooks")
    builder.add_edge("retrieve_runbooks", "grade_runbook_relevance")
    builder.add_conditional_edges(
        "grade_runbook_relevance",
        _route_after_grade,
        {
            "rewrite_runbook_query": "rewrite_runbook_query",
            "finalize_evidence": "finalize_evidence",
        },
    )
    builder.add_edge("rewrite_runbook_query", "retrieve_runbooks")
    builder.add_edge("finalize_evidence", END)
    return builder.compile()


# endregion runbook-subgraph
