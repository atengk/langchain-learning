"""双模 Milvus 存储工厂（Storage Factory）与混合检索向量知识库（Vector Knowledge Base）。

遵循 ADR-0001 与 ADR-0003 契约：
- 环境变量留空或 `STORAGE_BACKEND_MODE=local` 时自动回退本地 `milvus-lite`，
  并在退出上下文时显式释放 Windows 文件锁；
- 显式配置 `MILVUS_URI` 且处于 `auto` 模式时直连外部 Milvus 集群，建连或鉴权失败
  立即经 `redact_text` 脱敏 Fail-Fast，严禁静默降级回本地；
- 所有集合名强制经 `resolve_milvus_collection_name` 拼接 `MILVUS_COLLECTION_PREFIX` 隔离；
- 统一采用稠密 `FLOAT_VECTOR(COSINE)` + 客户端零依赖双语稀疏 `SPARSE_FLOAT_VECTOR(IP)` +
  Milvus 原生 `hybrid_search(RRFRanker)`，跨版本一致兼容 `milvus-lite 3.2+`、
  Milvus `v2.4.x` 与 `v2.5+/2.6+`。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import threading
from collections import Counter
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from typing import Any, Literal

import grpc
from langchain_core.callbacks import (
    AsyncCallbackManagerForRetrieverRun,
    CallbackManagerForRetrieverRun,
)
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.retrievers import BaseRetriever
from pydantic import BaseModel, ConfigDict, Field
from pymilvus import (
    AnnSearchRequest,
    AsyncMilvusClient,
    DataType,
    MilvusClient,
    RRFRanker,
)

from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text
from langchain_learning.storage import StorageConnectionError

DEFAULT_MILVUS_DB_NAME = "milvus.db"
DEFAULT_MILVUS_TIMEOUT_SECONDS = 10.0

MilvusBackend = Literal["milvus_lite", "milvus"]
MilvusSearchMode = Literal["dense", "sparse", "hybrid"]

_VALID_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_VALID_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_]+$")

_TECH_IDENTIFIER_RE = re.compile(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)+")
_ALNUM_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

_SPARSE_HASH_SPACE = 2_147_483_646
_RESERVED_SCHEMA_FIELDS = frozenset({"chunk_id", "text", "dense_vector", "sparse_vector"})

_LOCAL_REF_LOCK = threading.Lock()
_ACTIVE_LOCAL_MILVUS_REFS: dict[str, int] = {}


# region milvus-factory
def resolve_milvus_backend(settings: Settings | None = None) -> MilvusBackend:
    """根据环境配置契约推导当前生效的 Milvus 向量存储后端。

    Args:
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。

    Returns:
        `"milvus"`（`STORAGE_BACKEND_MODE=auto` 且已配置非空 `MILVUS_URI`）或 `"milvus_lite"`。
    """
    cfg = settings or get_settings()
    if cfg.storage_backend_mode == "local":
        return "milvus_lite"
    if cfg.milvus_uri is not None and cfg.milvus_uri.strip():
        return "milvus"
    return "milvus_lite"


def resolve_milvus_collection_name(
    name: str,
    *,
    settings: Settings | None = None,
) -> str:
    """校验集合标识并强制幂等拼接非空 `MILVUS_COLLECTION_PREFIX` 实现多项目逻辑隔离。

    Args:
        name: 目标集合后缀（或已携带相同前缀的集合名），仅允许字母、数字与下划线。
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。

    Returns:
        符合 Milvus 集合命名规则且携带规范前缀的完整集合名。

    Raises:
        ValueError: 当配置前缀为空或非法、集合后缀为空或含非法字符时抛出。
    """
    cfg = settings or get_settings()
    prefix = cfg.milvus_collection_prefix.strip()
    if not prefix or not _VALID_IDENTIFIER_RE.match(prefix):
        raise ValueError(
            f"MILVUS_COLLECTION_PREFIX 前缀 {prefix!r} 非法："
            "不能为空，且必须以字母或下划线开头、仅含字母数字与下划线。"
        )

    cleaned = name.strip()
    if not cleaned or not _VALID_SEGMENT_RE.match(cleaned):
        raise ValueError(f"Milvus 集合名 {name!r} 非法：不能为空，且仅允许字母、数字与下划线。")

    if cleaned.startswith(prefix):
        suffix = cleaned.removeprefix(prefix)
        if not suffix:
            raise ValueError(f"Milvus 集合名 {name!r} 缺少前缀 {prefix!r} 之后的业务后缀。")
        full_name = cleaned
    else:
        full_name = f"{prefix}{cleaned}"

    if not _VALID_IDENTIFIER_RE.match(full_name):
        raise ValueError(f"拼接后的 Milvus 集合名 {full_name!r} 非法：必须以字母或下划线开头。")
    return full_name


def _resolve_local_milvus_uri(
    cfg: Settings,
    *,
    db_path: str | Path | None,
    local_filename: str = DEFAULT_MILVUS_DB_NAME,
) -> str:
    """解析本地 milvus-lite 数据库文件路径并按需创建父目录。"""
    target = Path(db_path) if db_path is not None else cfg.storage_local_dir / local_filename
    resolved = target.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return str(resolved)


def _acquire_local_milvus_ref(local_uri: str) -> None:
    """记录同一本地 milvus-lite 路径的活跃上下文计数，防止嵌套上下文提前释放句柄。"""
    with _LOCAL_REF_LOCK:
        _ACTIVE_LOCAL_MILVUS_REFS[local_uri] = _ACTIVE_LOCAL_MILVUS_REFS.get(local_uri, 0) + 1


def _release_local_milvus_ref(local_uri: str) -> None:
    """当本地 milvus-lite 路径最后一个活跃上下文退出时，显式释放进程内服务与 Windows 文件锁。"""
    should_release = False
    with _LOCAL_REF_LOCK:
        remaining = _ACTIVE_LOCAL_MILVUS_REFS.get(local_uri, 0) - 1
        if remaining <= 0:
            _ACTIVE_LOCAL_MILVUS_REFS.pop(local_uri, None)
            should_release = True
        else:
            _ACTIVE_LOCAL_MILVUS_REFS[local_uri] = remaining

    if not should_release:
        return

    with suppress(Exception):
        from milvus_lite.server_manager import server_manager_instance

        server_manager_instance.release_server(local_uri)


def _build_external_milvus_kwargs(
    cfg: Settings,
    *,
    timeout_seconds: float,
) -> dict[str, Any]:
    """根据环境配置契约构造外部 Milvus 客户端连接参数。"""
    assert cfg.milvus_uri is not None
    kwargs: dict[str, Any] = {
        "uri": cfg.milvus_uri.strip(),
        "db_name": cfg.milvus_db_name,
        "timeout": timeout_seconds,
    }
    if cfg.milvus_token is not None:
        token = cfg.milvus_token.get_secret_value().strip()
        if token:
            kwargs["token"] = token
    return kwargs


def _wrap_milvus_error(
    resource_label: str,
    exc: Exception,
    cfg: Settings,
) -> StorageConnectionError:
    """将外部 Milvus 建连、鉴权或探活异常经全链路脱敏后包装为统一 Fail-Fast 异常。"""
    sanitized = redact_text(str(exc), settings=cfg).strip()
    return StorageConnectionError(
        f"外部 Milvus {resource_label}初始化失败（Fail-Fast，拒绝静默回退本地 milvus-lite）："
        f"{sanitized}。如需临时离线本地运行，请设置 STORAGE_BACKEND_MODE=local。"
    )


@contextmanager
def open_milvus_client(
    *,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    local_filename: str = DEFAULT_MILVUS_DB_NAME,
    timeout_seconds: float = DEFAULT_MILVUS_TIMEOUT_SECONDS,
) -> Iterator[MilvusClient]:
    """同步上下文管理式 Milvus 客户端工厂（本地 `milvus-lite` ↔ 外部 Milvus 集群）。

    Args:
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。
        db_path: 可选本地 `milvus-lite` 数据库路径覆盖，便于单测落入临时目录。
        local_filename: 本地回退时的默认文件名，默认 `milvus.db`。
        timeout_seconds: 外部 Milvus 建连与探活超时时间（秒），必须为正数。

    Yields:
        已完成连通性探活的 `MilvusClient` 实例。

    Raises:
        ValueError: `timeout_seconds` 非正数时抛出。
        StorageConnectionError: 外部 Milvus 不可达、超时或鉴权失败时经脱敏后立即 Fail-Fast 抛出。
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds 必须为正数。")

    cfg = settings or get_settings()
    backend = resolve_milvus_backend(cfg)

    if backend == "milvus":
        client: MilvusClient | None = None
        try:
            client = MilvusClient(
                **_build_external_milvus_kwargs(cfg, timeout_seconds=timeout_seconds)
            )
            client.list_collections(timeout=timeout_seconds)
        except Exception as exc:
            if client is not None:
                with suppress(Exception):
                    client.close()
            # 使用 from None 切断未脱敏原始异常链，防止 traceback 暴露 Token 或私有地址
            raise _wrap_milvus_error("向量客户端", exc, cfg) from None

        try:
            yield client
        finally:
            client.close()
        return

    local_uri = _resolve_local_milvus_uri(cfg, db_path=db_path, local_filename=local_filename)
    _acquire_local_milvus_ref(local_uri)
    local_client: MilvusClient | None = None
    try:
        local_client = MilvusClient(uri=local_uri)
        yield local_client
    finally:
        try:
            if local_client is not None:
                local_client.close()
        finally:
            _release_local_milvus_ref(local_uri)


async def _guard_local_async_alloc_timestamp(client: AsyncMilvusClient) -> None:
    """规避 pymilvus 3.0.x `async_grpc_handler.alloc_timestamp` 同步装饰器失效缺陷。

    `pymilvus` 在异步 `alloc_timestamp` 上误用了同步版 `@ignore_unimplemented(0)`，
    导致本地 `milvus-lite`（未实现 `AllocTimestamp` RPC）在异步建索引时抛出
    `StatusCode.UNIMPLEMENTED`。此处仅在当前本地 `milvus-lite` 客户端连接实例上兜底返回 0，
    不影响外部 Milvus 集群且不修改全局类定义。
    """
    await client.list_collections()
    handler = getattr(client, "_handler", None)
    if handler is None or getattr(handler, "_lc_alloc_timestamp_guarded", False):
        return
    original = handler.alloc_timestamp

    async def _safe_alloc_timestamp(*args: Any, **kwargs: Any) -> int:
        try:
            return int(await original(*args, **kwargs))
        except grpc.aio.AioRpcError as exc:
            if exc.code() == grpc.StatusCode.UNIMPLEMENTED:
                return 0
            raise

    handler.alloc_timestamp = _safe_alloc_timestamp
    handler._lc_alloc_timestamp_guarded = True


@asynccontextmanager
async def open_async_milvus_client(
    *,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    local_filename: str = DEFAULT_MILVUS_DB_NAME,
    timeout_seconds: float = DEFAULT_MILVUS_TIMEOUT_SECONDS,
) -> AsyncIterator[AsyncMilvusClient]:
    """异步上下文管理式 Milvus 客户端工厂（本地 `milvus-lite` ↔ 外部 Milvus 集群）。"""
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds 必须为正数。")

    cfg = settings or get_settings()
    backend = resolve_milvus_backend(cfg)

    if backend == "milvus":
        client: AsyncMilvusClient | None = None
        try:
            client = AsyncMilvusClient(
                **_build_external_milvus_kwargs(cfg, timeout_seconds=timeout_seconds)
            )
            await client.list_collections(timeout=timeout_seconds)
        except Exception as exc:
            if client is not None:
                with suppress(Exception):
                    await client.close()
            raise _wrap_milvus_error("异步向量客户端", exc, cfg) from None

        try:
            yield client
        finally:
            await client.close()
        return

    local_uri = _resolve_local_milvus_uri(cfg, db_path=db_path, local_filename=local_filename)
    _acquire_local_milvus_ref(local_uri)
    local_client: AsyncMilvusClient | None = None
    try:
        local_client = AsyncMilvusClient(uri=local_uri)
        await _guard_local_async_alloc_timestamp(local_client)
        yield local_client
    finally:
        try:
            if local_client is not None:
                await local_client.close()
        finally:
            _release_local_milvus_ref(local_uri)


# endregion milvus-factory


# region milvus-hybrid-kb
class BilingualSparseEncoder:
    """零依赖客户端中英双语稀疏词法编码器（适配 Milvus `SPARSE_FLOAT_VECTOR` + `IP`）。

    同时抽取复合技术标识符（错误码、HTTP Header、点分配置键）、普通英文数字词项、
    连续中文片段内的单字与双字 bigram，经确定性哈希与 L2 归一化输出稀疏权重字典，
    确保跨 `milvus-lite 3.2+`、Milvus `v2.4.x` 与 `v2.5+/2.6+` 行为 100% 一致。
    """

    def __init__(
        self,
        *,
        identifier_boost: float = 1.6,
        bigram_boost: float = 1.2,
    ) -> None:
        if identifier_boost <= 0 or bigram_boost <= 0:
            raise ValueError("词项加权系数必须为正数。")
        self._identifier_boost = identifier_boost
        self._bigram_boost = bigram_boost

    @staticmethod
    def _hash_term(term: str) -> int:
        digest = hashlib.sha256(term.encode("utf-8")).digest()
        return (int.from_bytes(digest[:4], "big") % _SPARSE_HASH_SPACE) + 1

    def encode_text(self, text: str) -> dict[int, float]:
        """将单段中英文混合文本编码为 L2 归一化的非空稀疏向量字典。"""
        lower = text.lower()
        term_counts: Counter[tuple[str, float]] = Counter()

        # 1. 保留完整技术标识符（如 ERR_QUOTA_4291、X-Idempotency-Key、rate_limit.burst）
        for ident in _TECH_IDENTIFIER_RE.findall(lower):
            term_counts[(f"id:{ident}", self._identifier_boost)] += 1

        # 2. 拆分英文/数字基础词项，兼顾局部匹配
        for tok in _ALNUM_TOKEN_RE.findall(lower):
            term_counts[(f"w:{tok}", 1.0)] += 1

        # 3. 仅在连续汉字片段内抽取单字与双字 bigram，避免跨标点或英文拼接伪词
        for run in _CJK_RUN_RE.findall(lower):
            for ch in run:
                term_counts[(f"c1:{ch}", 1.0)] += 1
            for idx in range(len(run) - 1):
                term_counts[(f"c2:{run[idx]}{run[idx + 1]}", self._bigram_boost)] += 1

        if not term_counts:
            # 空白或纯标点文本兜底非空槽位，避免 Milvus 写入空稀疏字典报错
            return {0: 1e-6}

        weights: dict[int, float] = {}
        for (term, boost), count in term_counts.items():
            slot = self._hash_term(term)
            sublinear_tf = (1.0 + math.log(count)) * boost
            weights[slot] = weights.get(slot, 0.0) + sublinear_tf

        norm = math.sqrt(sum(v * v for v in weights.values())) or 1.0
        return {slot: round(val / norm, 6) for slot, val in weights.items()}

    def encode_query(self, text: str) -> dict[int, float]:
        """编码单条检索查询为稀疏向量。"""
        return self.encode_text(text)

    def encode_documents(self, texts: Sequence[str]) -> list[dict[int, float]]:
        """批量编码文档文本列表为稀疏向量列表。"""
        return [self.encode_text(text) for text in texts]


class MilvusSearchHit(BaseModel):
    """单条向量知识库检索命中记录。"""

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    text: str
    score: float
    mode: MilvusSearchMode
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_document(self) -> Document:
        """转换为标准 LangChain `Document`，保留业务元数据与检索分数/模式。"""
        return Document(
            page_content=self.text,
            metadata={
                **self.metadata,
                "chunk_id": self.chunk_id,
                "retrieval_score": self.score,
                "retrieval_mode": self.mode,
            },
        )


def _sanitize_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """清洗文档元数据，过滤保留列与 None 值，确保可安全写入 Milvus 动态标量字段。"""
    cleaned: dict[str, Any] = {}
    for key, value in metadata.items():
        if key in _RESERVED_SCHEMA_FIELDS or value is None:
            continue
        if isinstance(value, (str, int, float, bool, list, dict)):
            cleaned[key] = value
        else:
            cleaned[key] = str(value)
    return cleaned


def _resolve_chunk_id(doc: Document, explicit_id: str | None) -> str:
    """优先取显式 ID 或 `metadata['chunk_id']`，缺省时基于内容与元数据生成稳定哈希 ID。"""
    candidate = explicit_id or doc.metadata.get("chunk_id")
    if candidate is not None:
        text_id = str(candidate).strip()
        if text_id:
            return text_id[:128]
    payload = json.dumps(
        {"text": doc.page_content, "metadata": _sanitize_metadata(doc.metadata)},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _parse_search_hits(
    raw_results: Sequence[Sequence[dict[str, Any]]],
    *,
    mode: MilvusSearchMode,
) -> list[MilvusSearchHit]:
    """将 pymilvus 检索响应解析为强类型 `MilvusSearchHit` 列表。"""
    if not raw_results:
        return []
    hits: list[MilvusSearchHit] = []
    for item in raw_results[0]:
        entity = dict(item.get("entity") or {})
        chunk_id = str(entity.pop("chunk_id", item.get("id", "")))
        text = str(entity.pop("text", ""))
        entity.pop("dense_vector", None)
        entity.pop("sparse_vector", None)
        hits.append(
            MilvusSearchHit(
                chunk_id=chunk_id,
                text=text,
                score=float(item.get("distance", 0.0)),
                mode=mode,
                metadata=entity,
            )
        )
    return hits


def _build_hybrid_requests(
    query_dense: list[float],
    query_sparse: dict[int, float],
    *,
    top_k: int,
    expr: str | None,
    candidate_k: int | None,
) -> list[AnnSearchRequest]:
    """构造同步与异步混合检索共用的稠密 + 稀疏双路 `AnnSearchRequest`。"""
    per_branch_limit = candidate_k if candidate_k is not None else max(top_k * 2, 10)
    return [
        AnnSearchRequest(
            data=[query_dense],
            anns_field="dense_vector",
            param={"metric_type": "COSINE"},
            limit=per_branch_limit,
            expr=expr,
        ),
        AnnSearchRequest(
            data=[query_sparse],
            anns_field="sparse_vector",
            param={"metric_type": "IP"},
            limit=per_branch_limit,
            expr=expr,
        ),
    ]


class _MilvusHybridRetriever(BaseRetriever):
    """面向 LangChain 生态的标准 `BaseRetriever` 适配器，支持同步与异步直连精排器。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    knowledge_base: MilvusVectorKnowledgeBase
    mode: MilvusSearchMode = "hybrid"
    top_k: int = Field(default=5, ge=1)
    expr: str | None = None
    rrf_k: int = Field(default=60, ge=1)
    candidate_k: int | None = None

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun,
    ) -> list[Document]:
        hits = self.knowledge_base.search(
            query,
            mode=self.mode,
            top_k=self.top_k,
            expr=self.expr,
            rrf_k=self.rrf_k,
            candidate_k=self.candidate_k,
        )
        return [hit.to_document() for hit in hits]

    async def _aget_relevant_documents(
        self,
        query: str,
        *,
        run_manager: AsyncCallbackManagerForRetrieverRun,
    ) -> list[Document]:
        if isinstance(self.knowledge_base.client, AsyncMilvusClient):
            hits = await self.knowledge_base.asearch(
                query,
                mode=self.mode,
                top_k=self.top_k,
                expr=self.expr,
                rrf_k=self.rrf_k,
                candidate_k=self.candidate_k,
            )
        else:
            hits = await asyncio.to_thread(
                self.knowledge_base.search,
                query,
                mode=self.mode,
                top_k=self.top_k,
                expr=self.expr,
                rrf_k=self.rrf_k,
                candidate_k=self.candidate_k,
            )
        return [hit.to_document() for hit in hits]


class MilvusVectorKnowledgeBase:
    """可复用的 Milvus 双模混合检索向量知识库（Vector Knowledge Base）原语。

    封装集合前缀隔离、稠密+稀疏 Schema 幂等建表、按 `chunk_id` 幂等 upsert、
    `dense`/`sparse`/`hybrid`（RRF）三模式检索与动态标量过滤，并经 `as_retriever()` 融入 LangChain。
    """

    def __init__(
        self,
        client: MilvusClient | AsyncMilvusClient,
        *,
        collection_name: str,
        embeddings: Embeddings,
        embedding_dims: int | None = None,
        sparse_encoder: BilingualSparseEncoder | None = None,
        settings: Settings | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self.client = client
        self.collection_name = resolve_milvus_collection_name(collection_name, settings=cfg)
        self.embeddings = embeddings
        self.sparse_encoder = sparse_encoder or BilingualSparseEncoder()

        if embedding_dims is not None:
            if embedding_dims <= 0:
                raise ValueError("embedding_dims 必须为正整数。")
            dims = embedding_dims
        else:
            inferred = getattr(embeddings, "dimensions", None)
            dims = (
                inferred
                if isinstance(inferred, int) and not isinstance(inferred, bool) and inferred > 0
                else cfg.embedding_dimensions
            )
        self.embedding_dims = dims

    def _require_sync_client(self) -> MilvusClient:
        if not isinstance(self.client, MilvusClient):
            raise TypeError(
                "同步方法需要经 open_milvus_client 获取 MilvusClient；"
                "若使用 AsyncMilvusClient，请改用异步方法"
                "（aensure_collection/aupsert_documents/asearch）。"
            )
        return self.client

    def _require_async_client(self) -> AsyncMilvusClient:
        if not isinstance(self.client, AsyncMilvusClient):
            raise TypeError(
                "异步方法需要经 open_async_milvus_client 获取 AsyncMilvusClient；"
                "若使用 MilvusClient，请调用对应的同步方法。"
            )
        return self.client

    def _build_schema_and_indexes(self) -> tuple[Any, Any]:
        schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=True)
        schema.add_field(
            field_name="chunk_id",
            datatype=DataType.VARCHAR,
            is_primary=True,
            max_length=128,
        )
        schema.add_field(field_name="text", datatype=DataType.VARCHAR, max_length=65535)
        schema.add_field(
            field_name="dense_vector",
            datatype=DataType.FLOAT_VECTOR,
            dim=self.embedding_dims,
        )
        schema.add_field(field_name="sparse_vector", datatype=DataType.SPARSE_FLOAT_VECTOR)

        index_params = MilvusClient.prepare_index_params()
        index_params.add_index(
            field_name="dense_vector",
            index_type="FLAT",
            metric_type="COSINE",
        )
        index_params.add_index(
            field_name="sparse_vector",
            index_type="SPARSE_INVERTED_INDEX",
            metric_type="IP",
        )
        return schema, index_params

    def _prepare_rows(
        self,
        documents: Sequence[Document],
        *,
        dense_vectors: Sequence[list[float]],
        ids: Sequence[str] | None,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        if ids is not None and len(ids) != len(documents):
            raise ValueError("ids 长度必须与 documents 长度一致。")
        sparse_vectors = self.sparse_encoder.encode_documents(
            [doc.page_content for doc in documents]
        )
        chunk_ids: list[str] = []
        rows: list[dict[str, Any]] = []
        for idx, doc in enumerate(documents):
            explicit_id = ids[idx] if ids is not None else None
            chunk_id = _resolve_chunk_id(doc, explicit_id)
            chunk_ids.append(chunk_id)
            rows.append(
                {
                    "chunk_id": chunk_id,
                    "text": doc.page_content,
                    "dense_vector": list(dense_vectors[idx]),
                    "sparse_vector": sparse_vectors[idx],
                    **_sanitize_metadata(doc.metadata),
                }
            )
        return chunk_ids, rows

    @staticmethod
    def _validate_search_args(
        mode: MilvusSearchMode,
        top_k: int,
        rrf_k: int,
        candidate_k: int | None = None,
    ) -> None:
        if mode not in ("dense", "sparse", "hybrid"):
            raise ValueError(f"不支持的检索模式 {mode!r}，仅支持 'dense'、'sparse' 或 'hybrid'。")
        if top_k <= 0:
            raise ValueError("top_k 必须为正整数。")
        if rrf_k <= 0:
            raise ValueError("rrf_k 必须为正整数。")
        if candidate_k is not None and candidate_k <= 0:
            raise ValueError("candidate_k 必须为正整数或 None。")

    def ensure_collection(self, *, drop_old: bool = False) -> str:
        """幂等创建（或加载已存在的）当前带前缀向量知识库集合。"""
        client = self._require_sync_client()
        exists = client.has_collection(self.collection_name)
        if exists and drop_old:
            client.drop_collection(self.collection_name)
            exists = False
        if not exists:
            schema, index_params = self._build_schema_and_indexes()
            client.create_collection(
                collection_name=self.collection_name,
                schema=schema,
                index_params=index_params,
                consistency_level="Strong",
            )
        else:
            client.load_collection(self.collection_name)
        return self.collection_name

    async def aensure_collection(self, *, drop_old: bool = False) -> str:
        """异步幂等创建（或加载已存在的）当前带前缀向量知识库集合。"""
        client = self._require_async_client()
        exists = await client.has_collection(self.collection_name)
        if exists and drop_old:
            await client.drop_collection(self.collection_name)
            exists = False
        if not exists:
            schema, index_params = self._build_schema_and_indexes()
            await client.create_collection(
                collection_name=self.collection_name,
                schema=schema,
                index_params=index_params,
                consistency_level="Strong",
            )
        else:
            await client.load_collection(self.collection_name)
        return self.collection_name

    def upsert_documents(
        self,
        documents: Sequence[Document],
        *,
        ids: Sequence[str] | None = None,
    ) -> list[str]:
        """按 `chunk_id` 幂等写入或覆写文档分块，同时生成稠密与稀疏双路向量。"""
        client = self._require_sync_client()
        if not documents:
            return []
        dense_vectors = self.embeddings.embed_documents([doc.page_content for doc in documents])
        chunk_ids, rows = self._prepare_rows(documents, dense_vectors=dense_vectors, ids=ids)
        client.upsert(collection_name=self.collection_name, data=rows)
        return chunk_ids

    async def aupsert_documents(
        self,
        documents: Sequence[Document],
        *,
        ids: Sequence[str] | None = None,
    ) -> list[str]:
        """异步按 `chunk_id` 幂等写入或覆写文档分块。"""
        client = self._require_async_client()
        if not documents:
            return []
        dense_vectors = await self.embeddings.aembed_documents(
            [doc.page_content for doc in documents]
        )
        chunk_ids, rows = self._prepare_rows(documents, dense_vectors=dense_vectors, ids=ids)
        await client.upsert(collection_name=self.collection_name, data=rows)
        return chunk_ids

    def search(
        self,
        query: str,
        *,
        mode: MilvusSearchMode = "hybrid",
        top_k: int = 5,
        expr: str | None = None,
        rrf_k: int = 60,
        candidate_k: int | None = None,
    ) -> list[MilvusSearchHit]:
        """执行纯稠密、纯稀疏或原生 RRF 混合检索（可选 Milvus 标量过滤表达式）。"""
        client = self._require_sync_client()
        self._validate_search_args(mode, top_k, rrf_k, candidate_k)

        if mode == "dense":
            query_dense = self.embeddings.embed_query(query)
            raw = client.search(
                collection_name=self.collection_name,
                data=[query_dense],
                anns_field="dense_vector",
                search_params={"metric_type": "COSINE"},
                limit=top_k,
                filter=expr or "",
                output_fields=["*"],
            )
            return _parse_search_hits(raw, mode="dense")

        if mode == "sparse":
            query_sparse = self.sparse_encoder.encode_query(query)
            raw = client.search(
                collection_name=self.collection_name,
                data=[query_sparse],
                anns_field="sparse_vector",
                search_params={"metric_type": "IP"},
                limit=top_k,
                filter=expr or "",
                output_fields=["*"],
            )
            return _parse_search_hits(raw, mode="sparse")

        reqs = _build_hybrid_requests(
            self.embeddings.embed_query(query),
            self.sparse_encoder.encode_query(query),
            top_k=top_k,
            expr=expr,
            candidate_k=candidate_k,
        )
        raw = client.hybrid_search(
            collection_name=self.collection_name,
            reqs=reqs,
            ranker=RRFRanker(k=rrf_k),
            limit=top_k,
            output_fields=["*"],
        )
        return _parse_search_hits(raw, mode="hybrid")

    async def asearch(
        self,
        query: str,
        *,
        mode: MilvusSearchMode = "hybrid",
        top_k: int = 5,
        expr: str | None = None,
        rrf_k: int = 60,
        candidate_k: int | None = None,
    ) -> list[MilvusSearchHit]:
        """异步执行纯稠密、纯稀疏或原生 RRF 混合检索（可选 Milvus 标量过滤表达式）。"""
        client = self._require_async_client()
        self._validate_search_args(mode, top_k, rrf_k, candidate_k)

        if mode == "dense":
            query_dense = await self.embeddings.aembed_query(query)
            raw = await client.search(
                collection_name=self.collection_name,
                data=[query_dense],
                anns_field="dense_vector",
                search_params={"metric_type": "COSINE"},
                limit=top_k,
                filter=expr or "",
                output_fields=["*"],
            )
            return _parse_search_hits(raw, mode="dense")

        if mode == "sparse":
            query_sparse = self.sparse_encoder.encode_query(query)
            raw = await client.search(
                collection_name=self.collection_name,
                data=[query_sparse],
                anns_field="sparse_vector",
                search_params={"metric_type": "IP"},
                limit=top_k,
                filter=expr or "",
                output_fields=["*"],
            )
            return _parse_search_hits(raw, mode="sparse")

        reqs = _build_hybrid_requests(
            await self.embeddings.aembed_query(query),
            self.sparse_encoder.encode_query(query),
            top_k=top_k,
            expr=expr,
            candidate_k=candidate_k,
        )
        raw = await client.hybrid_search(
            collection_name=self.collection_name,
            reqs=reqs,
            ranker=RRFRanker(k=rrf_k),
            limit=top_k,
            output_fields=["*"],
        )
        return _parse_search_hits(raw, mode="hybrid")

    def drop_collection(self) -> None:
        """安全删除当前带前缀的向量知识库集合（严禁越界影响其他集合）。"""
        client = self._require_sync_client()
        if client.has_collection(self.collection_name):
            client.drop_collection(self.collection_name)

    async def adrop_collection(self) -> None:
        """异步安全删除当前带前缀的向量知识库集合。"""
        client = self._require_async_client()
        if await client.has_collection(self.collection_name):
            await client.drop_collection(self.collection_name)

    def as_retriever(
        self,
        *,
        mode: MilvusSearchMode = "hybrid",
        top_k: int = 5,
        expr: str | None = None,
        rrf_k: int = 60,
        candidate_k: int | None = None,
    ) -> BaseRetriever:
        """导出标准 LangChain `BaseRetriever`，可直接对接 `get_reranker()` 与 Agent 工具。"""
        self._validate_search_args(mode, top_k, rrf_k, candidate_k)
        return _MilvusHybridRetriever(
            knowledge_base=self,
            mode=mode,
            top_k=top_k,
            expr=expr,
            rrf_k=rrf_k,
            candidate_k=candidate_k,
        )


# endregion milvus-hybrid-kb
