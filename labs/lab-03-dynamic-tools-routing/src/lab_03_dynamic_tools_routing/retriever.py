"""Lab 03 中英双语 BM25 工具检索器与语义检索器工厂。

LangChain 1.7 内置 `BM25ToolRetriever` 的分词正则为纯 ASCII `[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+`，
对纯中文查询分词结果为空、召回率为 0。本模块实现遵循官方 `ToolRetriever` 协议的
`BilingualBM25ToolRetriever`（支持中文单字/双字 bigram + 英文词项混合 BM25 打分），
同时提供 `build_tool_retriever` 一键切换官方 `EmbeddingToolRetriever`。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from langchain.agents.middleware import EmbeddingToolRetriever
from langchain.agents.middleware.tool_search import SearchHit, ToolRetriever
from langchain_core.embeddings import Embeddings
from langchain_core.tools import BaseTool

from lab_03_dynamic_tools_routing.schemas import RetrieverKind
from langchain_learning.models import get_embeddings

_ASCII_TOKEN_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


# region bilingual-retriever
def tokenize_bilingual(text: str) -> list[str]:
    """对中英混合文本执行双语分词（英文词项 + 中文单字与双字 bigram）。"""
    tokens = [word.casefold() for word in _ASCII_TOKEN_RE.findall(text)]
    for run in _CJK_RUN_RE.findall(text):
        tokens.extend(list(run))
        for idx in range(len(run) - 1):
            tokens.append(run[idx : idx + 2])
    return tokens


class BilingualBM25ToolRetriever:
    """遵循 LangChain 1.7 `ToolRetriever` 协议的中英双语 BM25 检索器。"""

    def __init__(self, *, k: int = 5, k1: float = 1.5, b: float = 0.75) -> None:
        self.k = k
        self.k1 = k1
        self.b = b

    def _tool_document(self, tool: BaseTool) -> list[str]:
        fields = [tool.name, tool.description, *tool.args.keys()]
        return tokenize_bilingual(" ".join(str(f) for f in fields if f))

    def retrieve(
        self,
        query: str,
        tools: Sequence[BaseTool],
        runtime: Any,  # noqa: ARG002 - ToolRetriever 协议签名
    ) -> list[SearchHit]:
        """按中英双语 BM25 相关性返回 Top-K 匹配工具（精确工具名命中置顶）。"""
        if not tools or self.k <= 0:
            return []

        query_tokens = tokenize_bilingual(query)
        exact = query.strip()
        if not query_tokens and not exact:
            return []

        docs = [self._tool_document(tool) for tool in tools]
        doc_count = len(docs)
        avg_len = sum(len(doc) for doc in docs) / max(doc_count, 1)

        doc_freq: Counter[str] = Counter()
        term_freqs: list[Counter[str]] = []
        for doc in docs:
            tf = Counter(doc)
            term_freqs.append(tf)
            for term in tf:
                doc_freq[term] += 1

        query_terms = set(query_tokens)
        ranked: list[tuple[bool, float, str, int]] = []
        for idx, (tool, doc, tf) in enumerate(zip(tools, docs, term_freqs, strict=True)):
            score = 0.0
            doc_len = len(doc)
            for term in query_terms:
                freq = tf.get(term, 0)
                if freq <= 0:
                    continue
                df = doc_freq[term]
                idf = math.log(1.0 + (doc_count - df + 0.5) / (df + 0.5))
                denom = freq + self.k1 * (1.0 - self.b + self.b * (doc_len / max(avg_len, 1.0)))
                score += idf * (freq * (self.k1 + 1.0)) / denom

            is_exact = tool.name == exact
            if score > 0.0 or is_exact:
                ranked.append((not is_exact, -score, tool.name, idx))

        ranked.sort()
        return [
            SearchHit(tool=tools[idx], score=round(-neg_score, 4))
            for _not_exact, neg_score, _name, idx in ranked[: self.k]
        ]


def build_tool_retriever(
    kind: RetrieverKind = "bilingual-bm25",
    *,
    k: int = 5,
    embeddings: Embeddings | None = None,
) -> ToolRetriever:
    """按检索器模式构造默认双语 BM25 或阿里云百炼语义向量工具检索器。"""
    if kind == "bilingual-bm25":
        return BilingualBM25ToolRetriever(k=k)
    emb = embeddings or get_embeddings()
    return EmbeddingToolRetriever(embeddings=emb, k=k)


# endregion bilingual-retriever
