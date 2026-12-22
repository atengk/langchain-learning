"""Lab 08 单程高精度 RAG 管线：标量过滤 + Milvus 混合召回（RRF）+ 二阶段精排 + 溯源合成。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from langchain_core.documents import BaseDocumentCompressor, Document
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate

from lab_08_hybrid_rag_rerank.ingestion import index_api_knowledge_base
from lab_08_hybrid_rag_rerank.schemas import (
    HybridRAGAnswer,
    HybridRAGResult,
    ModeComparisonReport,
    RerankShiftRecord,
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

DEFAULT_COLLECTION_SUFFIX = "lab08_api_specs"
DEFAULT_IDENTIFIER_BOOST = 3.5
_VERSION_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+$")

_SYNTHESIS_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "你是资深 API 架构规范顾问。请严格仅依据下方【精排证据片段】回答工程问题，"
            "严禁编造规范。\n"
            "输出要求：\n"
            "1. 在 summary 中给出准确、可执行的中文工程结论，"
            "并在关键事实后附带证据标记 [doc_id#section]；\n"
            "2. 在 citations 中列出实际引用到的 'doc_id#section' 列表；\n"
            "3. api_version 填写本次约束的目标版本（未指定过滤时填 'all'）。",
        ),
        (
            "human",
            "目标 API 版本约束：{target_version}\n"
            "工程问题：{query}\n\n"
            "【精排证据片段】\n{evidence_block}",
        ),
    ]
)


# region compare-modes
def build_version_filter_expr(api_version: str | None) -> str | None:
    """构造安全的 Milvus 标量版本过滤表达式（防御表达式注入）。"""
    if api_version is None or not api_version.strip():
        return None
    cleaned = api_version.strip()
    if cleaned.lower() == "all":
        return None
    if not _VERSION_TOKEN_RE.match(cleaned):
        raise ValueError(f"非法 api_version 值 {api_version!r}：仅允许字母、数字与 ._- 字符。")
    return f'api_version == "{cleaned}"'


def compare_retrieval_modes(
    kb: MilvusVectorKnowledgeBase,
    *,
    query: str,
    api_version: str | None = "v2",
    top_k: int = 8,
    rrf_k: int = 60,
) -> ModeComparisonReport:
    """在同一查询与标量过滤条件下并行对照纯稠密、纯稀疏与原生 RRF 混合检索。"""
    filter_expr = build_version_filter_expr(api_version)
    dense_hits = kb.search(query, mode="dense", top_k=top_k, expr=filter_expr)
    sparse_hits = kb.search(query, mode="sparse", top_k=top_k, expr=filter_expr)
    hybrid_hits = kb.search(query, mode="hybrid", top_k=top_k, expr=filter_expr, rrf_k=rrf_k)
    return ModeComparisonReport(
        query=query,
        api_version=api_version if filter_expr else None,
        filter_expr=filter_expr,
        dense_hits=dense_hits,
        sparse_hits=sparse_hits,
        hybrid_hits=hybrid_hits,
    )


# endregion compare-modes


def _build_rerank_shifts(
    coarse_docs: list[Document],
    reranked_docs: list[Document],
) -> list[RerankShiftRecord]:
    """对照粗排与精排名次，计算每条入围证据的位次跃迁（正数表示精排上升）。"""
    coarse_index = {
        str(doc.metadata["chunk_id"]): (idx + 1, float(doc.metadata.get("retrieval_score", 0.0)))
        for idx, doc in enumerate(coarse_docs)
    }
    shifts: list[RerankShiftRecord] = []
    for rerank_idx, doc in enumerate(reranked_docs, start=1):
        chunk_id = str(doc.metadata["chunk_id"])
        coarse_rank, coarse_score = coarse_index.get(chunk_id, (rerank_idx, 0.0))
        excerpt = doc.page_content.replace("\n", " ").strip()
        if len(excerpt) > 84:
            excerpt = f"{excerpt[:81]}..."
        shifts.append(
            RerankShiftRecord(
                chunk_id=chunk_id,
                doc_id=str(doc.metadata.get("doc_id", "")),
                api_version=str(doc.metadata.get("api_version", "")),
                section=str(doc.metadata.get("section", "")),
                coarse_rank=coarse_rank,
                rerank_rank=rerank_idx,
                rank_delta=coarse_rank - rerank_idx,
                coarse_score=round(coarse_score, 4),
                rerank_score=round(float(doc.metadata.get("relevance_score", 0.0)), 4),
                excerpt=excerpt,
            )
        )
    return shifts


def _format_evidence_block(reranked_docs: list[Document]) -> str:
    """将精排 Top-N 文档格式化为带显式 `[doc_id#section]` 标签的提示词证据块。"""
    blocks: list[str] = []
    for idx, doc in enumerate(reranked_docs, start=1):
        doc_id = doc.metadata.get("doc_id", "unknown")
        section = doc.metadata.get("section", "概览")
        version = doc.metadata.get("api_version", "unknown")
        score = float(doc.metadata.get("relevance_score", 0.0))
        blocks.append(
            f"--- 证据 {idx} [{doc_id}#{section}] "
            f"(api_version={version}, rerank_score={score:.4f}) ---\n"
            f"{doc.page_content}"
        )
    return "\n\n".join(blocks)


# region hybrid-rag-pipeline
def run_hybrid_rag(
    *,
    query: str,
    api_version: str | None = "v2",
    coarse_top_k: int = 8,
    rerank_top_n: int = 3,
    tier: Literal["fast", "smart"] = "fast",
    collection_name: str = DEFAULT_COLLECTION_SUFFIX,
    knowledge_dir: Path | None = None,
    drop_old: bool = False,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    embeddings: Embeddings | None = None,
    reranker: BaseDocumentCompressor | None = None,
    model: BaseChatModel | None = None,
    knowledge_base: MilvusVectorKnowledgeBase | None = None,
    indexed_chunk_count: int | None = None,
) -> HybridRAGResult:
    """运行 Lab 08 单程高精度管线：切分入库 → 标量过滤混合召回 → 二阶段精排 → 溯源合成。"""
    cfg = settings or get_settings()
    active_reranker = reranker or get_reranker(top_n=rerank_top_n, settings=cfg)

    if knowledge_base is not None:
        resolved_collection = knowledge_base.collection_name
        chunk_count = (
            indexed_chunk_count
            if indexed_chunk_count is not None
            else len(
                index_api_knowledge_base(
                    knowledge_base,
                    knowledge_dir=knowledge_dir,
                    drop_old=drop_old,
                )
            )
        )
        comparison = compare_retrieval_modes(
            knowledge_base,
            query=query,
            api_version=api_version,
            top_k=coarse_top_k,
        )
    else:
        active_embeddings = embeddings or get_embeddings(settings=cfg)
        with open_milvus_client(settings=cfg, db_path=db_path) as client:
            kb = MilvusVectorKnowledgeBase(
                client,
                collection_name=collection_name,
                embeddings=active_embeddings,
                sparse_encoder=BilingualSparseEncoder(identifier_boost=DEFAULT_IDENTIFIER_BOOST),
                settings=cfg,
            )
            indexed_ids = index_api_knowledge_base(
                kb,
                knowledge_dir=knowledge_dir,
                drop_old=drop_old,
            )
            resolved_collection = kb.collection_name
            chunk_count = len(indexed_ids)
            comparison = compare_retrieval_modes(
                kb,
                query=query,
                api_version=api_version,
                top_k=coarse_top_k,
            )

    coarse_docs = [hit.to_document() for hit in comparison.hybrid_hits]
    reranked_docs = list(active_reranker.compress_documents(coarse_docs, query))
    rerank_backend = (
        str(reranked_docs[0].metadata.get("rerank_backend", "unknown")) if reranked_docs else "none"
    )
    rerank_shifts = _build_rerank_shifts(coarse_docs, reranked_docs)

    # 召回为空时直接短路返回安全提示，严禁以空上下文调用对话模型诱发幻觉
    if not reranked_docs:
        target_label = comparison.api_version or "all"
        return HybridRAGResult(
            query=query,
            api_version=comparison.api_version,
            collection_name=resolved_collection,
            indexed_chunk_count=chunk_count,
            comparison=comparison,
            rerank_backend=rerank_backend,
            rerank_shifts=[],
            answer=HybridRAGAnswer(
                summary=(
                    f"在当前标量过滤条件（api_version={target_label}）下未检索到匹配的规范条款，"
                    "已安全中止生成以防编造答案，请核对目标版本号或扩展检索条件。"
                ),
                citations=[],
                api_version=target_label,
            ),
        )

    active_model = model or get_chat_model(tier=tier, settings=cfg)
    chain = _SYNTHESIS_PROMPT | active_model.with_structured_output(HybridRAGAnswer)
    answer = chain.invoke(
        {
            "target_version": comparison.api_version or "all",
            "query": query,
            "evidence_block": _format_evidence_block(reranked_docs),
        }
    )
    if not isinstance(answer, HybridRAGAnswer):
        answer = HybridRAGAnswer.model_validate(answer)

    return HybridRAGResult(
        query=query,
        api_version=comparison.api_version,
        collection_name=resolved_collection,
        indexed_chunk_count=chunk_count,
        comparison=comparison,
        rerank_backend=rerank_backend,
        rerank_shifts=rerank_shifts,
        answer=answer,
    )


# endregion hybrid-rag-pipeline
