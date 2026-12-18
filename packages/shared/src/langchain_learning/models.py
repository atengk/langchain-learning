"""统一模型工厂（Model Factory）：对话模型、文本向量与自封装重排器。

所有实验单元（Lab）与综合实战（Capstone）必须经由本模块获取模型实例，严禁硬编码厂商客户端：
- 对话与向量走 `langchain-openai`，按 `LLM_VENDOR_HINT` 隔离百炼专有 `enable_thinking` 参数；
- `OpenAIEmbeddings` 默认 `check_embedding_ctx_length=False` 与 `chunk_size=10` 兼容百炼协议；
- 重排模型基于 `dashscope 2.1.6`（`Client`/`AsyncClient`）自封装 `BaseDocumentCompressor`，彻底规避
  `langchain-community` 中 `DashScopeRerank` 硬编码覆写 `model` 字段的源码缺陷。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any, Literal

import dashscope
from langchain_core.callbacks import Callbacks
from langchain_core.documents import BaseDocumentCompressor, Document
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import ConfigDict, Field, SecretStr

from langchain_learning.config import Settings, get_settings

logger = logging.getLogger(__name__)

_TOKEN_PATTERN = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")


def _tokenize_for_lexical_score(text: str) -> set[str]:
    """对中英文混合文本做轻量零依赖分词（英文词项 + 中文单字与双字 bigram）。"""
    lower = text.lower()
    raw_tokens = _TOKEN_PATTERN.findall(lower)
    tokens = set(raw_tokens)
    cjk_chars = [ch for ch in raw_tokens if "\u4e00" <= ch <= "\u9fff"]
    for idx in range(len(cjk_chars) - 1):
        tokens.add(cjk_chars[idx] + cjk_chars[idx + 1])
    return tokens


class LocalLexicalReranker(BaseDocumentCompressor):
    """零依赖本地词法重排器。

    当 `RERANK_PROVIDER=auto` 且未配置百炼重排密钥时作为优雅降级实现，同时兼作离线测试替身。
    """

    top_n: int = Field(default=5, ge=1)

    def compress_documents(
        self,
        documents: Sequence[Document],
        query: str,
        callbacks: Callbacks | None = None,
    ) -> Sequence[Document]:
        """按查询词项覆盖率与命中密度对候选文档排序并返回前 `top_n` 条。

        Args:
            documents: 召回的候选文档列表。
            query: 用户检索问题。
            callbacks: 可选 LangChain 回调。

        Returns:
            附带 `relevance_score` 与 `rerank_backend` 元数据的重排文档列表。
        """
        if not documents:
            return []

        query_tokens = _tokenize_for_lexical_score(query)
        scored: list[tuple[float, int, Document]] = []
        for idx, doc in enumerate(documents):
            doc_tokens = _tokenize_for_lexical_score(doc.page_content)
            if not query_tokens or not doc_tokens:
                score = 0.0
            else:
                overlap = len(query_tokens & doc_tokens)
                score = round(overlap / len(query_tokens), 4)
            scored.append((score, -idx, doc))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        results: list[Document] = []
        for score, _neg_idx, doc in scored[: self.top_n]:
            metadata = {
                **doc.metadata,
                "relevance_score": score,
                "rerank_backend": "local-lexical",
            }
            results.append(Document(page_content=doc.page_content, metadata=metadata))
        return results

    async def acompress_documents(
        self,
        documents: Sequence[Document],
        query: str,
        callbacks: Callbacks | None = None,
    ) -> Sequence[Document]:
        """异步重排入口（纯 CPU 词法计算，直接复用同步实现）。"""
        return self.compress_documents(documents, query, callbacks=callbacks)


class DashScopeV2Reranker(BaseDocumentCompressor):
    """基于 `dashscope 2.1.6` 原生 Client/AsyncClient 的阿里云百炼文本重排器。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    api_key: SecretStr
    model: str = Field(default="gte-rerank-v2")
    top_n: int = Field(default=5, ge=1)
    timeout_seconds: float = Field(default=30.0, gt=0)

    def _build_ranked_documents(
        self,
        documents: Sequence[Document],
        results: Sequence[Any],
    ) -> list[Document]:
        ranked: list[Document] = []
        for item in results:
            if 0 <= item.index < len(documents):
                src = documents[item.index]
                metadata = {
                    **src.metadata,
                    "relevance_score": float(item.relevance_score),
                    "rerank_backend": f"dashscope:{self.model}",
                }
                ranked.append(Document(page_content=src.page_content, metadata=metadata))
        return ranked

    def compress_documents(
        self,
        documents: Sequence[Document],
        query: str,
        callbacks: Callbacks | None = None,
    ) -> Sequence[Document]:
        """同步调用阿里云百炼原生文本重排接口。"""
        if not documents:
            return []
        with dashscope.Client(
            api_key=self.api_key.get_secret_value(),
            timeout=self.timeout_seconds,
        ) as client:
            resp = client.rerank.create(
                model=self.model,
                query=query,
                documents=[doc.page_content for doc in documents],
                top_n=min(self.top_n, len(documents)),
                return_documents=False,
            )
        return self._build_ranked_documents(documents, resp.results)

    async def acompress_documents(
        self,
        documents: Sequence[Document],
        query: str,
        callbacks: Callbacks | None = None,
    ) -> Sequence[Document]:
        """异步调用阿里云百炼原生文本重排接口。"""
        if not documents:
            return []
        async with dashscope.AsyncClient(
            api_key=self.api_key.get_secret_value(),
            timeout=self.timeout_seconds,
        ) as client:
            resp = await client.rerank.create(
                model=self.model,
                query=query,
                documents=[doc.page_content for doc in documents],
                top_n=min(self.top_n, len(documents)),
                return_documents=False,
            )
        return self._build_ranked_documents(documents, resp.results)


# region model-factory
def get_chat_model(
    tier: Literal["fast", "smart"] = "fast",
    *,
    thinking: bool = False,
    temperature: float = 0.0,
    settings: Settings | None = None,
    **kwargs: Any,
) -> BaseChatModel:
    """按能力档位构造无状态对话模型实例。

    Args:
        tier: 能力档位，`fast` 对应轻量快速模型（默认 `qwen3.8-flash`），
            `smart` 对应高推理主力模型（默认 `qwen4-max`）。
        thinking: 是否开启混合思考模式（仅当端点识别为 `dashscope` 时注入
            `extra_body={"enable_thinking": thinking}`，避免非百炼兼容服务报 400）。
        temperature: 采样温度，默认 `0.0` 保证工程任务稳定可复现。
        settings: 可选显式配置快照；缺省时读取当前环境配置契约。
        **kwargs: 透传给 `ChatOpenAI` 的其他扩展参数。

    Returns:
        已配置超时、重试与厂商兼容参数的 `BaseChatModel` 实例。

    Raises:
        ValueError: 非本地 Ollama 端点且缺少可用 API Key 时立即 Fail-Fast。
    """
    cfg = settings or get_settings()
    vendor = cfg.resolve_vendor()
    api_key = cfg.resolve_llm_api_key()

    if not api_key:
        if vendor == "ollama":
            api_key = "ollama-local"
        else:
            raise ValueError(
                "未检测到可用对话模型密钥：请在 .env 中配置 DASHSCOPE_API_KEY 或 LLM_API_KEY。"
            )

    model_name = cfg.llm_fast_model if tier == "fast" else cfg.llm_smart_model
    extra_body = dict(kwargs.pop("extra_body", {}) or {})
    if vendor == "dashscope":
        extra_body.setdefault("enable_thinking", thinking)
    elif thinking:
        logger.warning(
            "当前对话端点厂商识别为 %s，未自动注入百炼专有 enable_thinking 参数。",
            vendor,
        )

    init_kwargs: dict[str, Any] = {
        "model": model_name,
        "base_url": cfg.llm_base_url,
        "api_key": SecretStr(api_key),
        "temperature": temperature,
        "timeout": cfg.llm_timeout_seconds,
        "max_retries": cfg.llm_max_retries,
        **kwargs,
    }
    if extra_body:
        init_kwargs["extra_body"] = extra_body

    return ChatOpenAI(**init_kwargs)


def get_embeddings(
    *,
    settings: Settings | None = None,
    **kwargs: Any,
) -> Embeddings:
    """构造无状态文本向量嵌入模型实例。

    强制默认 `check_embedding_ctx_length=False`（防止 tiktoken 发送 token ID 数组触发百炼 400）
    与 `chunk_size=10`（遵守百炼 `text-embedding-v4` 单批条数上限）。

    Args:
        settings: 可选显式配置快照。
        **kwargs: 透传给 `OpenAIEmbeddings` 的扩展参数。

    Returns:
        已配置安全默认值与超时的 `Embeddings` 实例。
    """
    cfg = settings or get_settings()
    base_url = cfg.embedding_base_url or cfg.llm_base_url
    raw_key = (
        cfg.embedding_api_key.get_secret_value().strip()
        if cfg.embedding_api_key is not None
        else None
    ) or cfg.resolve_llm_api_key()

    is_ollama = "11434" in base_url.lower() or "ollama" in base_url.lower()
    if not raw_key:
        if is_ollama:
            raw_key = "ollama-local"
        else:
            raise ValueError(
                "未检测到可用向量模型密钥：请配置 EMBEDDING_API_KEY 或 DASHSCOPE_API_KEY。"
            )

    return OpenAIEmbeddings(
        model=cfg.embedding_model,
        base_url=base_url,
        api_key=SecretStr(raw_key),
        dimensions=cfg.embedding_dimensions,
        check_embedding_ctx_length=False,
        chunk_size=cfg.embedding_chunk_size,
        timeout=cfg.embedding_timeout_seconds,
        **kwargs,
    )


def get_reranker(
    *,
    top_n: int = 5,
    settings: Settings | None = None,
) -> BaseDocumentCompressor:
    """构造文档重排压缩器（百炼原生 `gte-rerank-v2` 或零依赖本地词法降级）。

    Args:
        top_n: 重排后保留的最高分文档数量。
        settings: 可选显式配置快照。

    Returns:
        实现 `BaseDocumentCompressor` 契约的重排器实例。
    """
    cfg = settings or get_settings()
    backend = cfg.resolve_rerank_backend()
    if backend == "local":
        logger.info("当前启用零依赖本地词法重排器（配置百炼密钥可切换 gte-rerank-v2 语义精排）。")
        return LocalLexicalReranker(top_n=top_n)

    raw_key = (
        cfg.rerank_api_key.get_secret_value().strip()
        if cfg.rerank_api_key is not None and cfg.rerank_api_key.get_secret_value().strip()
        else cfg.dashscope_api_key.get_secret_value().strip()  # type: ignore[union-attr]
    )
    return DashScopeV2Reranker(
        api_key=SecretStr(raw_key),
        model=cfg.rerank_model,
        top_n=top_n,
        timeout_seconds=cfg.rerank_timeout_seconds,
    )


# endregion model-factory
