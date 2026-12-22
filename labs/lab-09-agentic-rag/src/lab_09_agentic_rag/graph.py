"""Lab 09 6 节点自反思 Agentic RAG LangGraph 状态机实现。

节点拓扑：
  START -> retrieve -> grade_documents
    ├─ 存在高相关证据 -> generate_grounded -> verify_citations
    │     ├─ 引用核验通过 -> END (grounded)
    │     ├─ 核验失败且未超重试上限 -> generate_grounded (带错因纠偏)
    │     └─ 核验失败且超上限 -> refuse_with_gap -> END (refused)
    ├─ 证据不足且 rewrite_count < max_rewrites -> rewrite_query -> retrieve
    └─ 证据不足且达到 max_rewrites -> refuse_with_gap -> END (refused)

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from langchain_core.documents import BaseDocumentCompressor
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from lab_09_agentic_rag.ingestion import index_compliance_knowledge_base
from lab_09_agentic_rag.schemas import (
    AgenticRAGReport,
    AgenticRAGState,
    EvidenceItem,
    GroundedDraftOutput,
    QueryRewriteOutput,
    RelevanceGradeBatch,
)
from langchain_learning import (
    BilingualSparseEncoder,
    MilvusVectorKnowledgeBase,
    Settings,
    get_chat_model,
    get_embeddings,
    get_reranker,
    get_settings,
    open_milvus_client,
)

DEFAULT_COLLECTION_SUFFIX = "lab09_compliance_manual"
_INLINE_CITE_RE = re.compile(r"\[(C\d+)\]")

_GRADE_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "你是严格的企业合规与故障应急审计员。请逐条审查【候选证据】是否能直接回答【原始问题】。\n"
            "判定铁律：\n"
            "1. 只有当证据明确包含回答原始问题所需的具体制度、阈值、SLA 或处置步骤时"
            "才标 relevant=true；\n"
            "2. 若证据仅在表面词面相似或完全属于其他主题（如问题问差旅报销而证据讲支付/脱敏），"
            "必须严格标 relevant=false，绝不宽容放行；\n"
            "3. 若全部证据不相关，在 gap_note 中指出缺失的主题线索。",
        ),
        (
            "human",
            "【原始问题】{original_query}\n"
            "【当前检索词】{current_query}\n\n"
            "【候选证据】\n{candidates_block}",
        ),
    ]
)

_REWRITE_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "你是检索查询优化专家。上一轮检索未命中足够相关的合规或故障处置条款。\n"
            "请结合原始问题、历史已尝试检索词与缺失线索，将口语化/模糊表达改写为更精准的"
            "企业数据合规或生产故障运维专业术语检索词（避免与历史查询重复）。",
        ),
        (
            "human",
            "【原始问题】{original_query}\n"
            "【历史已尝试检索词】{history_block}\n"
            "【上一轮缺失线索】{gap_note}",
        ),
    ]
)

_GENERATE_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "你是零幻觉合规与生产故障问答专家。严格仅依据下方【有效证据】回答原始问题，严禁补充未出现的规定。\n"
            "强制引用格式：\n"
            "1. 正文中每条关键结论末尾必须用方括号标注对应证据编号，如 [C1]、[C2]；\n"
            "2. cited_ids 必须严格列出正文中实际标注的全部证据编号，"
            "且只能从有效证据编号集合中选取；\n"
            "3. 严禁编造任何不存在的编号。",
        ),
        (
            "human",
            "【原始问题】{original_query}\n【有效证据】\n{evidence_block}\n{retry_feedback}",
        ),
    ]
)


def _format_evidence_lines(items: list[EvidenceItem]) -> str:
    return "\n\n".join(
        f"[{item.evidence_id}] ({item.doc_id}#{item.section} | domain={item.domain}, "
        f"rerank={item.rerank_score:.4f})\n{item.text}"
        for item in items
    )


# region verify-citations-node
def verify_citations_deterministically(
    draft_answer: str,
    cited_ids: list[str],
    graded_docs: list[EvidenceItem],
) -> list[str]:
    """纯确定性零幻觉引用核验规则（零模型调用，100% 可断言）。

    核验四条硬约束：
    1. 模型声明的 `cited_ids` 非空；
    2. 回答正文包含至少一处 `[Cx]` 内联证据标注；
    3. `cited_ids` 与正文 `[Cx]` 中的每个编号均真实存在于通过评分的 `graded_docs` 中；
    4. 正文内联标注集合与结构化 `cited_ids` 集合完全一致。
    """
    valid_ids = {item.evidence_id for item in graded_docs}
    normalized_declared = [cid.strip() for cid in cited_ids if cid.strip()]
    inline_ids = _INLINE_CITE_RE.findall(draft_answer)

    errors: list[str] = []
    if not normalized_declared:
        errors.append("模型未声明任何引用编号（cited_ids 为空）")
    if not inline_ids:
        errors.append("回答正文缺少内联证据标注（如 [C1]）")

    unknown_declared = sorted({cid for cid in normalized_declared if cid not in valid_ids})
    if unknown_declared:
        errors.append(f"cited_ids 含不存在于有效证据集的伪造编号：{unknown_declared}")

    unknown_inline = sorted({cid for cid in inline_ids if cid not in valid_ids})
    if unknown_inline:
        errors.append(f"正文内联标注含伪造证据编号：{unknown_inline}")

    declared_set = set(normalized_declared)
    inline_set = set(inline_ids)
    if declared_set and inline_set and declared_set != inline_set:
        diff = sorted(declared_set ^ inline_set)
        errors.append(f"正文内联引用与 cited_ids 声明不一致：{diff}")

    return errors


# endregion verify-citations-node


# region build-agentic-graph
def build_agentic_rag_graph(
    kb: MilvusVectorKnowledgeBase,
    *,
    reranker: BaseDocumentCompressor | None = None,
    model: BaseChatModel | None = None,
    tier: Literal["fast", "smart"] = "fast",
    coarse_top_k: int = 6,
    rerank_top_n: int = 3,
    settings: Settings | None = None,
) -> Any:
    """编译 Lab 09 的 6 节点自反思 Agentic RAG LangGraph 状态机。"""
    cfg = settings or get_settings()
    active_reranker = reranker or get_reranker(top_n=rerank_top_n, settings=cfg)
    active_model = model or get_chat_model(tier=tier, settings=cfg)

    grader_chain = _GRADE_PROMPT | active_model.with_structured_output(RelevanceGradeBatch)
    rewriter_chain = _REWRITE_PROMPT | active_model.with_structured_output(QueryRewriteOutput)
    generator_chain = _GENERATE_PROMPT | active_model.with_structured_output(GroundedDraftOutput)

    def retrieve(state: AgenticRAGState) -> dict[str, Any]:
        query = state["current_query"]
        hits = kb.search(query, mode="hybrid", top_k=coarse_top_k)
        coarse_docs = [h.to_document() for h in hits]
        reranked = list(active_reranker.compress_documents(coarse_docs, query))

        evidence_items = [
            EvidenceItem(
                evidence_id=f"C{idx}",
                chunk_id=str(doc.metadata.get("chunk_id", f"chunk-{idx}")),
                doc_id=str(doc.metadata.get("doc_id", "unknown")),
                domain=str(doc.metadata.get("domain", "unknown")),
                severity=str(doc.metadata.get("severity", "normal")),
                section=str(doc.metadata.get("section", "概览")),
                rerank_score=round(float(doc.metadata.get("relevance_score", 0.0)), 4),
                text=doc.page_content,
            )
            for idx, doc in enumerate(reranked, start=1)
        ]
        round_no = len(state.get("query_history", [])) + 1
        return {
            "retrieved_docs": evidence_items,
            "query_history": [query],
            "audit_trace": [
                f"[第 {round_no} 轮 retrieve] 混合检索+精排返回 {len(evidence_items)} 条候选"
            ],
        }

    def grade_documents(
        state: AgenticRAGState,
    ) -> Command[Literal["generate_grounded", "rewrite_query", "refuse_with_gap"]]:
        candidates = state.get("retrieved_docs", [])
        rewrite_count = state.get("rewrite_count", 0)
        max_rewrites = state.get("max_rewrites", 2)

        if not candidates:
            gap = "当前检索词未命中任何候选片段"
            if rewrite_count < max_rewrites:
                return Command(
                    goto="rewrite_query",
                    update={
                        "graded_docs": [],
                        "all_graded_snapshot": [],
                        "gap_note": gap,
                        "audit_trace": ["[grade_documents] 候选为空 → 路由至 rewrite_query"],
                    },
                )
            return Command(
                goto="refuse_with_gap",
                update={
                    "graded_docs": [],
                    "all_graded_snapshot": [],
                    "gap_note": gap,
                    "audit_trace": ["[grade_documents] 候选为空且达改写上限 → 熔断拒答"],
                },
            )

        raw_batch = grader_chain.invoke(
            {
                "original_query": state["original_query"],
                "current_query": state["current_query"],
                "candidates_block": _format_evidence_lines(candidates),
            }
        )
        batch = (
            raw_batch
            if isinstance(raw_batch, RelevanceGradeBatch)
            else RelevanceGradeBatch.model_validate(raw_batch)
        )
        decision_map = {d.evidence_id.strip(): d for d in batch.decisions}

        annotated: list[EvidenceItem] = []
        relevant_docs: list[EvidenceItem] = []
        for item in candidates:
            decision = decision_map.get(item.evidence_id)
            is_rel = bool(decision and decision.relevant)
            reason = decision.reason if decision else "未通过相关性评分"
            updated = item.model_copy(update={"relevant": is_rel, "grade_reason": reason})
            annotated.append(updated)
            if is_rel:
                relevant_docs.append(updated)

        if relevant_docs:
            ids_str = ", ".join(item.evidence_id for item in relevant_docs)
            return Command(
                goto="generate_grounded",
                update={
                    "graded_docs": relevant_docs,
                    "all_graded_snapshot": annotated,
                    "gap_note": "",
                    "audit_trace": [
                        f"[grade_documents] 通过 {len(relevant_docs)}/{len(annotated)} 条"
                        f"（{ids_str}）→ 路由至 generate_grounded"
                    ],
                },
            )

        gap_note = batch.gap_note.strip() or "未检索到可直接支撑原始问题的合规/故障条款"
        if rewrite_count < max_rewrites:
            return Command(
                goto="rewrite_query",
                update={
                    "graded_docs": [],
                    "all_graded_snapshot": annotated,
                    "gap_note": gap_note,
                    "audit_trace": [
                        f"[grade_documents] 有效证据 0/{len(annotated)}（已改写 "
                        f"{rewrite_count}/{max_rewrites}）→ 路由至 rewrite_query"
                    ],
                },
            )
        return Command(
            goto="refuse_with_gap",
            update={
                "graded_docs": [],
                "all_graded_snapshot": annotated,
                "gap_note": gap_note,
                "audit_trace": [
                    f"[grade_documents] 有效证据 0/{len(annotated)} 且触达改写上限 "
                    f"max_rewrites={max_rewrites} → 熔断转 refuse_with_gap"
                ],
            },
        )

    def rewrite_query(state: AgenticRAGState) -> dict[str, Any]:
        history = state.get("query_history", [])
        raw_rewrite = rewriter_chain.invoke(
            {
                "original_query": state["original_query"],
                "history_block": "\n".join(f"- {q}" for q in history),
                "gap_note": state.get("gap_note", ""),
            }
        )
        out = (
            raw_rewrite
            if isinstance(raw_rewrite, QueryRewriteOutput)
            else QueryRewriteOutput.model_validate(raw_rewrite)
        )
        next_count = state.get("rewrite_count", 0) + 1
        rewritten = out.rewritten_query.strip() or state["original_query"]
        return {
            "current_query": rewritten,
            "rewrite_count": next_count,
            "audit_trace": [f"[rewrite_query #{next_count}] 改写检索词 → {rewritten}"],
        }

    def generate_grounded(state: AgenticRAGState) -> dict[str, Any]:
        graded_docs = state.get("graded_docs", [])
        prev_errors = state.get("citation_errors", [])
        retry_feedback = (
            "\n【上一轮引用核验失败，请严格修正以下问题】\n- " + "\n- ".join(prev_errors)
            if prev_errors
            else ""
        )
        raw_draft = generator_chain.invoke(
            {
                "original_query": state["original_query"],
                "evidence_block": _format_evidence_lines(graded_docs),
                "retry_feedback": retry_feedback,
            }
        )
        draft = (
            raw_draft
            if isinstance(raw_draft, GroundedDraftOutput)
            else GroundedDraftOutput.model_validate(raw_draft)
        )
        return {
            "draft_answer": draft.answer.strip(),
            "cited_ids": [cid.strip() for cid in draft.cited_ids if cid.strip()],
            "audit_trace": [
                f"[generate_grounded] 生成溯源草稿（声明引用：{draft.cited_ids or '无'}）"
            ],
        }

    def verify_citations(
        state: AgenticRAGState,
    ) -> Command[Literal["generate_grounded", "refuse_with_gap", "__end__"]]:
        graded_docs = state.get("graded_docs", [])
        draft_answer = state.get("draft_answer", "")
        cited_ids = state.get("cited_ids", [])
        retry_count = state.get("citation_retry_count", 0)
        max_citation_retries = state.get("max_citation_retries", 1)

        errors = verify_citations_deterministically(draft_answer, cited_ids, graded_docs)
        if not errors:
            valid_map = {item.evidence_id: item for item in graded_docs}
            normalized_cited = [cid.strip() for cid in cited_ids if cid.strip()]
            unique_cited = list(dict.fromkeys(normalized_cited))
            cited_evidence = [valid_map[cid] for cid in unique_cited]
            trace = [
                *state.get("audit_trace", []),
                f"[verify_citations] 确定性引用核验通过（合法引用：{unique_cited}）",
            ]
            report = AgenticRAGReport(
                status="grounded",
                original_query=state["original_query"],
                final_query=state["current_query"],
                query_history=list(state.get("query_history", [])),
                rewrite_count=state.get("rewrite_count", 0),
                max_rewrites=state.get("max_rewrites", 2),
                citation_retry_count=retry_count,
                citation_errors=[],
                answer=draft_answer,
                cited_evidence=cited_evidence,
                graded_evidence=list(state.get("all_graded_snapshot", graded_docs)),
                audit_trace=trace,
            )
            return Command(
                goto=END,
                update={
                    "status": "grounded",
                    "citation_errors": [],
                    "final_report": report,
                    "audit_trace": [trace[-1]],
                },
            )

        if retry_count < max_citation_retries:
            next_retry = retry_count + 1
            return Command(
                goto="generate_grounded",
                update={
                    "citation_retry_count": next_retry,
                    "citation_errors": errors,
                    "audit_trace": [
                        f"[verify_citations] 核验拦截（{'; '.join(errors)}）"
                        f"→ 触发第 {next_retry}/{max_citation_retries} 次纠偏重生成"
                    ],
                },
            )

        return Command(
            goto="refuse_with_gap",
            update={
                "citation_errors": errors,
                "gap_note": f"引用核验连续失败：{'; '.join(errors)}",
                "audit_trace": [
                    f"[verify_citations] 核验连续失败达上限（{'; '.join(errors)}）→ 降级拒答"
                ],
            },
        )

    def refuse_with_gap(state: AgenticRAGState) -> dict[str, Any]:
        citation_errors = state.get("citation_errors", [])
        rewrite_count = state.get("rewrite_count", 0)
        max_rewrites = state.get("max_rewrites", 2)
        default_gap = "当前手册未收录可直接回答该问题的规范条款"
        gap_note = (state.get("gap_note") or default_gap).strip().rstrip("。.") or default_gap

        if citation_errors:
            refusal_reason = f"引用核验安全熔断：{'; '.join(citation_errors)}"
        else:
            refusal_reason = (
                f"经 {rewrite_count}/{max_rewrites} 轮查询改写仍未命中高相关证据：{gap_note}"
            )
        escalation = (
            "请联系数据安全官（DPO）或对应域值班指挥官（Incident Commander）确认最新制度，"
            "切勿依据未收录或未经核验的推测执行生产变更。"
        )
        refusal_text = (
            f"无法基于《企业数据合规与生产故障处置手册》给出可靠答复（已触发诚实拒答保护）。"
            f"原因：{refusal_reason}。建议：{escalation}"
        )
        trace_entry = "[refuse_with_gap] 触发零幻觉安全拒答（status=refused）"
        report = AgenticRAGReport(
            status="refused",
            original_query=state["original_query"],
            final_query=state["current_query"],
            query_history=list(state.get("query_history", [])),
            rewrite_count=rewrite_count,
            max_rewrites=max_rewrites,
            citation_retry_count=state.get("citation_retry_count", 0),
            citation_errors=list(citation_errors),
            answer=refusal_text,
            cited_evidence=[],
            graded_evidence=list(state.get("all_graded_snapshot", [])),
            refusal_reason=refusal_reason,
            escalation_guidance=escalation,
            audit_trace=[*state.get("audit_trace", []), trace_entry],
        )
        return {
            "status": "refused",
            "final_report": report,
            "audit_trace": [trace_entry],
        }

    builder = StateGraph(AgenticRAGState)
    builder.add_node("retrieve", retrieve)
    builder.add_node("grade_documents", grade_documents)
    builder.add_node("rewrite_query", rewrite_query)
    builder.add_node("generate_grounded", generate_grounded)
    builder.add_node("verify_citations", verify_citations)
    builder.add_node("refuse_with_gap", refuse_with_gap)

    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "grade_documents")
    builder.add_edge("rewrite_query", "retrieve")
    builder.add_edge("generate_grounded", "verify_citations")
    builder.add_edge("refuse_with_gap", END)
    return builder.compile()


def run_agentic_rag(
    *,
    query: str,
    max_rewrites: int = 2,
    max_citation_retries: int = 1,
    coarse_top_k: int = 6,
    rerank_top_n: int = 3,
    tier: Literal["fast", "smart"] = "fast",
    collection_name: str = DEFAULT_COLLECTION_SUFFIX,
    knowledge_dir: Path | None = None,
    drop_old: bool = True,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    embeddings: Embeddings | None = None,
    reranker: BaseDocumentCompressor | None = None,
    model: BaseChatModel | None = None,
) -> AgenticRAGReport:
    """一键运行 Lab 09 自反思 Agentic RAG（建库 + 6 节点图执行 + 闭环释放存储）。"""
    normalized_query = query.strip()
    if not normalized_query:
        raise ValueError("query 不能为空。")
    if max_rewrites < 0:
        raise ValueError("max_rewrites 不能为负数。")
    if max_citation_retries < 0:
        raise ValueError("max_citation_retries 不能为负数。")
    if coarse_top_k < 1 or rerank_top_n < 1:
        raise ValueError("coarse_top_k 与 rerank_top_n 必须为正整数。")

    cfg = settings or get_settings()
    active_embeddings = embeddings or get_embeddings(settings=cfg)

    with open_milvus_client(settings=cfg, db_path=db_path) as client:
        kb = MilvusVectorKnowledgeBase(
            client,
            collection_name=collection_name,
            embeddings=active_embeddings,
            sparse_encoder=BilingualSparseEncoder(identifier_boost=3.0),
            settings=cfg,
        )
        index_compliance_knowledge_base(kb, knowledge_dir=knowledge_dir, drop_old=drop_old)
        graph = build_agentic_rag_graph(
            kb,
            reranker=reranker,
            model=model,
            tier=tier,
            coarse_top_k=coarse_top_k,
            rerank_top_n=rerank_top_n,
            settings=cfg,
        )
        final_state = graph.invoke(
            {
                "original_query": normalized_query,
                "current_query": normalized_query,
                "query_history": [],
                "rewrite_count": 0,
                "max_rewrites": max_rewrites,
                "citation_retry_count": 0,
                "max_citation_retries": max_citation_retries,
                "audit_trace": [],
            }
        )
        return final_state["final_report"]


# endregion build-agentic-graph
