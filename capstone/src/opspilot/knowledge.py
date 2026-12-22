"""OpsPilot 运维语料两段式切分、Milvus 幂等入库与二阶段混合精排检索。

遵循 ADR-0001 与 ADR-0003 契约：
- 加载 `capstone/data/knowledge/` 下 7 篇结构化中文运维语料（拓扑规范 / Runbook / 历史复盘），
  解析 YAML Frontmatter 强元数据并执行 Markdown 标题 + 递归字符两段式切分；
- 复用公共底座 `MilvusVectorKnowledgeBase` 实现前缀隔离集合、按 `chunk_id` 幂等写入、
  安全防注入标量过滤、原生 RRF 混合召回与百炼/词法二阶段精排。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from langchain_core.documents import BaseDocumentCompressor, Document
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)
from pydantic import BaseModel, ConfigDict, Field

from langchain_learning import MilvusVectorKnowledgeBase
from opspilot.schemas import ALLOWED_SERVICES, DocType, RunbookCitation

DEFAULT_KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "data" / "knowledge"
DEFAULT_COLLECTION_NAME = "opspilot_runbooks"
DEFAULT_IDENTIFIER_BOOST = 3.5

_ALLOWED_DOC_TYPES: frozenset[str] = frozenset({"architecture", "runbook", "postmortem"})
_ALLOWED_SERVICE_FILTERS: frozenset[str] = frozenset((*ALLOWED_SERVICES, "platform"))
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_HEADERS_TO_SPLIT = [
    ("#", "h1"),
    ("##", "h2"),
    ("###", "h3"),
]


class KnowledgeSearchResult(BaseModel):
    """OpsPilot 混合检索与二阶段精排返回快照。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    query: str
    filter_expr: str | None = None
    coarse_count: int = Field(ge=0)
    reranked_docs: list[Document] = Field(default_factory=list)
    citations: list[RunbookCitation] = Field(default_factory=list)


# region knowledge-ingestion
def _parse_frontmatter(raw_text: str, source_name: str) -> tuple[dict[str, Any], str]:
    """解析运维 Markdown 文档顶部 YAML Frontmatter 元数据与正文。"""
    stripped = raw_text.lstrip()
    if not stripped.startswith("---"):
        raise ValueError(f"运维文档 {source_name} 缺少 YAML Frontmatter 元数据头。")
    parts = stripped.split("---", 2)
    if len(parts) < 3:
        raise ValueError(f"运维文档 {source_name} 的 YAML Frontmatter 未正常闭合。")
    frontmatter = yaml.safe_load(parts[1]) or {}
    if not isinstance(frontmatter, dict):
        raise ValueError(f"运维文档 {source_name} 的 Frontmatter 必须为键值映射。")
    return frontmatter, parts[2].strip()


def _require_str(frontmatter: dict[str, Any], key: str, source_name: str) -> str:
    value = frontmatter.get(key)
    if value is None or not str(value).strip():
        raise ValueError(f"运维文档 {source_name} 缺少必填 Frontmatter 字段：{key}。")
    return str(value).strip()


def load_and_split_ops_docs(
    knowledge_dir: Path | None = None,
    *,
    chunk_size: int = 380,
    chunk_overlap: int = 40,
) -> list[Document]:
    """加载 7 篇结构化中文运维语料并执行 Markdown 标题 + 递归字符两段式切分。"""
    target_dir = knowledge_dir or DEFAULT_KNOWLEDGE_DIR
    md_files = sorted(target_dir.glob("*.md"))
    if not md_files:
        raise FileNotFoundError(f"在目录 {target_dir} 中未找到任何 Markdown 运维语料文档。")

    header_splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=_HEADERS_TO_SPLIT,
        strip_headers=False,
    )
    body_splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", "。", "；", " ", ""],
    )

    chunks: list[Document] = []
    for md_path in md_files:
        frontmatter, body = _parse_frontmatter(
            md_path.read_text(encoding="utf-8"),
            md_path.name,
        )
        doc_id = _require_str(frontmatter, "doc_id", md_path.name)
        doc_type = _require_str(frontmatter, "doc_type", md_path.name)
        service = _require_str(frontmatter, "service", md_path.name)
        severity = _require_str(frontmatter, "severity", md_path.name)
        version = _require_str(frontmatter, "version", md_path.name)
        title = str(frontmatter.get("title") or doc_id).strip()

        if doc_type not in _ALLOWED_DOC_TYPES:
            raise ValueError(f"运维文档 {md_path.name} 的 doc_type 非法：{doc_type!r}。")
        if service not in _ALLOWED_SERVICE_FILTERS:
            raise ValueError(f"运维文档 {md_path.name} 的 service 非法：{service!r}。")

        header_docs = header_splitter.split_text(body)
        fine_docs = body_splitter.split_documents(header_docs)
        for idx, piece in enumerate(fine_docs, start=1):
            section_parts = [
                str(piece.metadata[k]).strip() for k in ("h2", "h3") if piece.metadata.get(k)
            ]
            section = (
                " / ".join(section_parts)
                if section_parts
                else str(piece.metadata.get("h1") or "概览").strip()
            )
            chunk_id = f"{doc_id}::c{idx:02d}"
            chunks.append(
                Document(
                    page_content=piece.page_content.strip(),
                    metadata={
                        "chunk_id": chunk_id,
                        "doc_id": doc_id,
                        "doc_type": doc_type,
                        "service": service,
                        "severity": severity,
                        "version": version,
                        "doc_title": title,
                        "section": section,
                        "source": md_path.name,
                    },
                )
            )
    return chunks


def index_ops_knowledge_base(
    kb: MilvusVectorKnowledgeBase,
    *,
    knowledge_dir: Path | None = None,
    drop_old: bool = False,
) -> list[str]:
    """同步幂等建集合并将运维语料切分写入共享 Milvus 向量知识库。"""
    kb.ensure_collection(drop_old=drop_old)
    chunks = load_and_split_ops_docs(knowledge_dir=knowledge_dir)
    return kb.upsert_documents(chunks)


async def aindex_ops_knowledge_base(
    kb: MilvusVectorKnowledgeBase,
    *,
    knowledge_dir: Path | None = None,
    drop_old: bool = False,
) -> list[str]:
    """异步幂等建集合并将运维语料切分写入共享 Milvus 向量知识库。"""
    await kb.aensure_collection(drop_old=drop_old)
    chunks = load_and_split_ops_docs(knowledge_dir=knowledge_dir)
    return await kb.aupsert_documents(chunks)


# endregion knowledge-ingestion


# region knowledge-search
def build_ops_filter_expr(
    *,
    service: str | None = None,
    doc_type: str | None = None,
    include_platform: bool = False,
) -> str | None:
    """构造白名单校验后的 Milvus 标量过滤表达式，杜绝表达式注入。"""
    clauses: list[str] = []
    if service is not None and service.strip():
        cleaned_service = service.strip()
        if (
            not _SAFE_TOKEN_RE.match(cleaned_service)
            or cleaned_service not in _ALLOWED_SERVICE_FILTERS
        ):
            raise ValueError(f"非法服务标量过滤值：{service!r}。")
        if include_platform and cleaned_service != "platform":
            clauses.append(f'service in ["{cleaned_service}", "platform"]')
        else:
            clauses.append(f'service == "{cleaned_service}"')

    if doc_type is not None and doc_type.strip():
        cleaned_type = doc_type.strip()
        if not _SAFE_TOKEN_RE.match(cleaned_type) or cleaned_type not in _ALLOWED_DOC_TYPES:
            raise ValueError(f"非法文档类型标量过滤值：{doc_type!r}。")
        clauses.append(f'doc_type == "{cleaned_type}"')

    return " and ".join(clauses) if clauses else None


def _build_citations(docs: list[Document]) -> list[RunbookCitation]:
    citations: list[RunbookCitation] = []
    for doc in docs:
        doc_type_raw = str(doc.metadata.get("doc_type", "runbook"))
        doc_type: DocType = (
            doc_type_raw if doc_type_raw in _ALLOWED_DOC_TYPES else "runbook"  # type: ignore[assignment]
        )
        score = float(doc.metadata.get("relevance_score", doc.metadata.get("retrieval_score", 0.0)))
        citations.append(
            RunbookCitation(
                doc_id=str(doc.metadata.get("doc_id", "unknown")),
                section=str(doc.metadata.get("section", "概览")),
                doc_type=doc_type,
                score=max(0.0, round(score, 4)),
            )
        )
    return citations


def search_ops_knowledge_base(
    kb: MilvusVectorKnowledgeBase,
    *,
    query: str,
    reranker: BaseDocumentCompressor,
    service: str | None = None,
    doc_type: str | None = None,
    include_platform: bool = False,
    coarse_top_k: int = 8,
    rerank_top_n: int = 3,
    rrf_k: int = 60,
) -> KnowledgeSearchResult:
    """同步执行标量过滤 + Milvus RRF 混合召回 + 二阶段精排。"""
    filter_expr = build_ops_filter_expr(
        service=service,
        doc_type=doc_type,
        include_platform=include_platform,
    )
    hits = kb.search(query, mode="hybrid", top_k=coarse_top_k, expr=filter_expr, rrf_k=rrf_k)
    coarse_docs = [hit.to_document() for hit in hits]
    if not coarse_docs:
        return KnowledgeSearchResult(
            query=query,
            filter_expr=filter_expr,
            coarse_count=0,
            reranked_docs=[],
            citations=[],
        )
    reranked = list(reranker.compress_documents(coarse_docs, query))[:rerank_top_n]
    return KnowledgeSearchResult(
        query=query,
        filter_expr=filter_expr,
        coarse_count=len(coarse_docs),
        reranked_docs=reranked,
        citations=_build_citations(reranked),
    )


async def asearch_ops_knowledge_base(
    kb: MilvusVectorKnowledgeBase,
    *,
    query: str,
    reranker: BaseDocumentCompressor,
    service: str | None = None,
    doc_type: str | None = None,
    include_platform: bool = False,
    coarse_top_k: int = 8,
    rerank_top_n: int = 3,
    rrf_k: int = 60,
) -> KnowledgeSearchResult:
    """异步执行标量过滤 + Milvus RRF 混合召回 + 二阶段精排。"""
    filter_expr = build_ops_filter_expr(
        service=service,
        doc_type=doc_type,
        include_platform=include_platform,
    )
    hits = await kb.asearch(
        query,
        mode="hybrid",
        top_k=coarse_top_k,
        expr=filter_expr,
        rrf_k=rrf_k,
    )
    coarse_docs = [hit.to_document() for hit in hits]
    if not coarse_docs:
        return KnowledgeSearchResult(
            query=query,
            filter_expr=filter_expr,
            coarse_count=0,
            reranked_docs=[],
            citations=[],
        )
    reranked = list(await reranker.acompress_documents(coarse_docs, query))[:rerank_top_n]
    return KnowledgeSearchResult(
        query=query,
        filter_expr=filter_expr,
        coarse_count=len(coarse_docs),
        reranked_docs=reranked,
        citations=_build_citations(reranked),
    )


# endregion knowledge-search
