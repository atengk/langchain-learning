"""Lab 09 企业数据合规与生产故障处置手册切分与 Milvus 幂等入库。

完全独立于 Lab 08 语料与代码，仅复用公共底座包 `langchain_learning` 的 Milvus 向量知识库原语。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from langchain_core.documents import Document
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)

from langchain_learning import MilvusVectorKnowledgeBase

DEFAULT_KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "data" / "knowledge"
_HEADERS_TO_SPLIT = [("#", "h1"), ("##", "h2"), ("###", "h3")]


def _parse_frontmatter(raw_text: str, source_name: str) -> tuple[dict[str, Any], str]:
    """解析规范手册顶部 YAML Frontmatter 元数据与正文内容。"""
    stripped = raw_text.lstrip()
    if not stripped.startswith("---"):
        raise ValueError(f"手册文档 {source_name} 缺少 YAML Frontmatter 元数据头。")
    parts = stripped.split("---", 2)
    if len(parts) < 3:
        raise ValueError(f"手册文档 {source_name} 的 YAML Frontmatter 未正常闭合。")
    frontmatter = yaml.safe_load(parts[1]) or {}
    if not isinstance(frontmatter, dict):
        raise ValueError(f"手册文档 {source_name} 的 Frontmatter 必须为键值映射。")
    return frontmatter, parts[2].strip()


def _require_field(frontmatter: dict[str, Any], key: str, source_name: str) -> str:
    value = frontmatter.get(key)
    if value is None or not str(value).strip():
        raise ValueError(f"手册文档 {source_name} 缺少必填 Frontmatter 字段：{key}。")
    return str(value).strip()


# region compliance-ingestion
def load_and_split_compliance_docs(
    knowledge_dir: Path | None = None,
    *,
    chunk_size: int = 360,
    chunk_overlap: int = 40,
) -> list[Document]:
    """加载《企业数据合规与生产故障处置手册》并执行标题+递归两段式切分。"""
    target_dir = knowledge_dir or DEFAULT_KNOWLEDGE_DIR
    md_files = sorted(target_dir.glob("*.md"))
    if not md_files:
        raise FileNotFoundError(f"在目录 {target_dir} 中未找到任何手册 Markdown 文档。")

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
        frontmatter, body = _parse_frontmatter(md_path.read_text(encoding="utf-8"), md_path.name)
        doc_id = _require_field(frontmatter, "doc_id", md_path.name)
        domain = _require_field(frontmatter, "domain", md_path.name)
        severity = _require_field(frontmatter, "severity", md_path.name)
        doc_title = str(frontmatter.get("title") or doc_id).strip()

        fine_docs = body_splitter.split_documents(header_splitter.split_text(body))
        for idx, piece in enumerate(fine_docs, start=1):
            section_parts = [
                str(piece.metadata[k]).strip() for k in ("h2", "h3") if piece.metadata.get(k)
            ]
            section = (
                " / ".join(section_parts)
                if section_parts
                else str(piece.metadata.get("h1") or "概览").strip()
            )
            chunks.append(
                Document(
                    page_content=piece.page_content.strip(),
                    metadata={
                        "chunk_id": f"{doc_id}::c{idx:02d}",
                        "doc_id": doc_id,
                        "doc_title": doc_title,
                        "domain": domain,
                        "severity": severity,
                        "section": section,
                        "source": md_path.name,
                    },
                )
            )
    return chunks


def index_compliance_knowledge_base(
    kb: MilvusVectorKnowledgeBase,
    *,
    knowledge_dir: Path | None = None,
    drop_old: bool = False,
) -> list[str]:
    """幂等创建集合并将合规与故障处置手册写入共享 Milvus 向量知识库。"""
    kb.ensure_collection(drop_old=drop_old)
    docs = load_and_split_compliance_docs(knowledge_dir=knowledge_dir)
    return kb.upsert_documents(docs)


# endregion compliance-ingestion
