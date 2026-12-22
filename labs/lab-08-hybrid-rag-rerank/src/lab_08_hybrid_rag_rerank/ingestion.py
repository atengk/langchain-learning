"""Lab 08 多版本 API 规范 Markdown 两段式切分与 Milvus 幂等入库。

先按 Markdown 标题层级切分保留 `section` 语义边界，再经递归字符切分控制块长，
最后为每块注入 `chunk_id`、`doc_id`、`api_version`、`category`、`section`、`source`
结构化元数据并幂等写入共享 `MilvusVectorKnowledgeBase`。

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

_HEADERS_TO_SPLIT = [
    ("#", "h1"),
    ("##", "h2"),
    ("###", "h3"),
]


# region split-and-index
def _parse_frontmatter(raw_text: str, source_name: str) -> tuple[dict[str, Any], str]:
    """解析 Markdown 规范文档顶部 YAML Frontmatter 元数据与正文内容。"""
    stripped = raw_text.lstrip()
    if not stripped.startswith("---"):
        raise ValueError(f"规范文档 {source_name} 缺少 YAML Frontmatter 元数据头。")
    parts = stripped.split("---", 2)
    if len(parts) < 3:
        raise ValueError(f"规范文档 {source_name} 的 YAML Frontmatter 未正常闭合。")
    frontmatter = yaml.safe_load(parts[1]) or {}
    if not isinstance(frontmatter, dict):
        raise ValueError(f"规范文档 {source_name} 的 Frontmatter 必须为键值映射。")
    return frontmatter, parts[2].strip()


def _require_frontmatter_str(frontmatter: dict[str, Any], key: str, source_name: str) -> str:
    """校验并提取非空字符串 Frontmatter 字段，防止缺失值被静默转为 'None'。"""
    value = frontmatter.get(key)
    if value is None or not str(value).strip():
        raise ValueError(f"规范文档 {source_name} 缺少必填 Frontmatter 字段：{key}。")
    return str(value).strip()


def load_and_split_api_docs(
    knowledge_dir: Path | None = None,
    *,
    chunk_size: int = 360,
    chunk_overlap: int = 40,
) -> list[Document]:
    """加载多版本 API 规范 Markdown 语料并执行两段式结构化切分。

    Args:
        knowledge_dir: 语料目录路径，缺省使用本实验单元内置 `data/knowledge`。
        chunk_size: 递归二次切分的最大单块字符数。
        chunk_overlap: 相邻块的重叠字符数，防止跨块丢上下文。

    Returns:
        携带完整结构化元数据与确定性 `chunk_id` 的 LangChain `Document` 列表。
    """
    target_dir = knowledge_dir or DEFAULT_KNOWLEDGE_DIR
    md_files = sorted(target_dir.glob("*.md"))
    if not md_files:
        raise FileNotFoundError(f"在目录 {target_dir} 中未找到任何 Markdown 知识文档。")

    header_splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=_HEADERS_TO_SPLIT,
        strip_headers=False,
    )
    body_splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", "。", "；", " ", ""],
    )

    all_chunks: list[Document] = []
    for md_path in md_files:
        frontmatter, body = _parse_frontmatter(
            md_path.read_text(encoding="utf-8"),
            md_path.name,
        )
        doc_id = _require_frontmatter_str(frontmatter, "doc_id", md_path.name)
        api_version = _require_frontmatter_str(frontmatter, "api_version", md_path.name)
        category = _require_frontmatter_str(frontmatter, "category", md_path.name)
        doc_title = str(frontmatter.get("title") or doc_id).strip()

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
            metadata = {
                "chunk_id": chunk_id,
                "doc_id": doc_id,
                "doc_title": doc_title,
                "api_version": api_version,
                "category": category,
                "section": section,
                "source": md_path.name,
            }
            all_chunks.append(Document(page_content=piece.page_content.strip(), metadata=metadata))
    return all_chunks


def index_api_knowledge_base(
    kb: MilvusVectorKnowledgeBase,
    *,
    knowledge_dir: Path | None = None,
    drop_old: bool = False,
) -> list[str]:
    """幂等建集合并将切分后的多版本 API 规范写入共享 Milvus 向量知识库。"""
    kb.ensure_collection(drop_old=drop_old)
    chunks = load_and_split_api_docs(knowledge_dir=knowledge_dir)
    return kb.upsert_documents(chunks)


# endregion split-and-index
