"""统一存储工厂（Storage Factory）：双模检查点（Checkpointer）与长期记忆存储（Memory Store）。

遵循 ADR-0001 与 ADR-0002 契约：
- 环境变量留空或 `STORAGE_BACKEND_MODE=local` 时自动回退本地独立双库 WAL SQLite（含 `sqlite-vec`）；
- 显式配置 `POSTGRES_URI` 且处于 `auto` 模式时直连外部 PostgreSQL（含 `pgvector`），
  失败立即经 `redact_text` 脱敏 Fail-Fast；
- 所有客户端以同步/异步上下文管理器成对提供，进入时执行幂等 `.setup()`，退出时闭环释放连接。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    AsyncExitStack,
    ExitStack,
    asynccontextmanager,
    contextmanager,
)
from pathlib import Path
from typing import Any, Literal

from langchain_core.embeddings import Embeddings
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.store.base import BaseStore, IndexConfig
from langgraph.store.postgres import PostgresStore
from langgraph.store.postgres.aio import AsyncPostgresStore
from langgraph.store.sqlite import SqliteStore
from langgraph.store.sqlite.aio import AsyncSqliteStore

from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text

DEFAULT_CHECKPOINTS_DB_NAME = "checkpoints.sqlite"
DEFAULT_STORE_DB_NAME = "store.sqlite"
SQLITE_BUSY_TIMEOUT_MS = 5000

StorageBackend = Literal["sqlite", "postgres"]


class StorageConnectionError(RuntimeError):
    """存储后端建连、初始化或运行时环境不兼容时的脱敏 Fail-Fast 异常。"""


# region storage-factory
def resolve_storage_backend(settings: Settings | None = None) -> StorageBackend:
    """根据环境配置契约推导当前生效的持久化存储后端。

    Args:
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。

    Returns:
        `"postgres"`（`STORAGE_BACKEND_MODE=auto` 且已配置非空 `POSTGRES_URI`）或 `"sqlite"`。
    """
    cfg = settings or get_settings()
    if cfg.storage_backend_mode == "local":
        return "sqlite"
    if cfg.postgres_uri is not None and cfg.postgres_uri.get_secret_value().strip():
        return "postgres"
    return "sqlite"


def _resolve_sqlite_conn_string(
    cfg: Settings,
    *,
    db_path: str | Path | None,
    default_filename: str,
) -> tuple[str, bool]:
    """解析本地 SQLite 连接路径并按需自动创建父目录。

    Returns:
        `(conn_string, is_memory)` 二元组。
    """
    if db_path is not None:
        raw = str(db_path).strip()
        if raw == ":memory:":
            return ":memory:", True
        target = Path(db_path)
    else:
        target = cfg.storage_local_dir / default_filename

    target.parent.mkdir(parents=True, exist_ok=True)
    return str(target), False


def _configure_sqlite_sync(conn: Any, *, is_memory: bool) -> None:
    """为本地文件型同步 SQLite 连接开启 WAL 日志模式与忙等待超时。"""
    if is_memory:
        return
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS};")


async def _configure_sqlite_async(conn: Any, *, is_memory: bool) -> None:
    """为本地文件型异步 SQLite 连接开启 WAL 日志模式与忙等待超时。"""
    if is_memory:
        return
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS};")


def _resolve_postgres_uri(cfg: Settings) -> str:
    """提取已校验的非空 PostgreSQL 连接串。"""
    assert cfg.postgres_uri is not None
    return cfg.postgres_uri.get_secret_value().strip()


def _wrap_postgres_error(
    resource_label: str,
    exc: Exception,
    cfg: Settings,
) -> StorageConnectionError:
    """将 PostgreSQL 建连或迁移异常经全链路脱敏后包装为统一 Fail-Fast 异常。"""
    sanitized = redact_text(str(exc), settings=cfg).strip()
    return StorageConnectionError(
        f"外部 PostgreSQL {resource_label}初始化失败（Fail-Fast，拒绝静默回退本地 SQLite）："
        f"{sanitized}。如需临时离线本地运行，请设置 STORAGE_BACKEND_MODE=local。"
    )


def _ensure_postgres_async_loop_compatible() -> None:
    """守卫 Windows ProactorEventLoop 与 psycopg 异步驱动的已知不兼容问题。"""
    loop = asyncio.get_running_loop()
    proactor_cls = getattr(asyncio, "ProactorEventLoop", None)
    is_proactor = (proactor_cls is not None and isinstance(loop, proactor_cls)) or (
        type(loop).__name__.endswith("ProactorEventLoop")
    )
    if is_proactor:
        raise StorageConnectionError(
            "检测到当前异步事件循环为 Windows ProactorEventLoop，"
            "psycopg 异步 PostgreSQL 驱动无法在该循环下运行。"
            "请改用 SelectorEventLoop（例如：asyncio.run(main(), "
            "loop_factory=asyncio.SelectorEventLoop) 或在入口显式配置 "
            "WindowsSelectorEventLoopPolicy），或设置 STORAGE_BACKEND_MODE=local 走本地 SQLite。"
        )


def _resolve_index_config(
    cfg: Settings,
    *,
    embeddings: Embeddings | None,
    embedding_dims: int | None,
    index_fields: Sequence[str] | None,
    index: IndexConfig | None,
) -> IndexConfig | None:
    """将显式嵌入模型参数或原生 `IndexConfig` 统一解析为 Store 向量索引配置。"""
    if index is not None:
        if embeddings is not None or embedding_dims is not None or index_fields is not None:
            raise ValueError(
                "已显式传入 index 时，不能同时指定 embeddings、embedding_dims 或 index_fields。"
            )
        return index
    if embeddings is None:
        if embedding_dims is not None or index_fields is not None:
            raise ValueError(
                "未传入 embeddings 或 index 时，无法单独指定 embedding_dims/index_fields。"
            )
        return None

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

    resolved: dict[str, Any] = {"dims": dims, "embed": embeddings}
    if index_fields is not None:
        resolved["fields"] = list(index_fields)
    return resolved  # type: ignore[return-value]


@contextmanager
def _open_sync_storage[ResourceT](
    *,
    cfg: Settings,
    resource_label: str,
    db_path: str | Path | None,
    sqlite_filename: str,
    postgres_factory: Callable[[str], AbstractContextManager[ResourceT]],
    sqlite_factory: Callable[[str], AbstractContextManager[ResourceT]],
) -> Iterator[ResourceT]:
    """统一的同步双模存储生命周期管理器（建连 + WAL/幂等 setup + 脱敏 Fail-Fast）。"""
    backend = resolve_storage_backend(cfg)
    stack = ExitStack()
    if backend == "postgres":
        uri = _resolve_postgres_uri(cfg)
        try:
            resource: Any = stack.enter_context(postgres_factory(uri))
            resource.setup()
        except Exception as exc:
            stack.close()
            # 使用 from None 切断未脱敏原始异常链，防止 traceback 暴露明文凭据
            raise _wrap_postgres_error(resource_label, exc, cfg) from None
    else:
        conn_str, is_memory = _resolve_sqlite_conn_string(
            cfg,
            db_path=db_path,
            default_filename=sqlite_filename,
        )
        try:
            resource = stack.enter_context(sqlite_factory(conn_str))
            _configure_sqlite_sync(resource.conn, is_memory=is_memory)
            resource.setup()
        except Exception:
            stack.close()
            raise

    with stack:
        yield resource


@asynccontextmanager
async def _open_async_storage[ResourceT](
    *,
    cfg: Settings,
    resource_label: str,
    db_path: str | Path | None,
    sqlite_filename: str,
    postgres_factory: Callable[[str], AbstractAsyncContextManager[ResourceT]],
    sqlite_factory: Callable[[str], AbstractAsyncContextManager[ResourceT]],
) -> AsyncIterator[ResourceT]:
    """统一的异步双模存储生命周期管理器（事件循环守卫 + 建连 + WAL/setup + 脱敏 Fail-Fast）。"""
    backend = resolve_storage_backend(cfg)
    stack = AsyncExitStack()
    if backend == "postgres":
        _ensure_postgres_async_loop_compatible()
        uri = _resolve_postgres_uri(cfg)
        try:
            resource: Any = await stack.enter_async_context(postgres_factory(uri))
            await resource.setup()
        except Exception as exc:
            await stack.aclose()
            # 使用 from None 切断未脱敏原始异常链，防止 traceback 暴露明文凭据
            raise _wrap_postgres_error(resource_label, exc, cfg) from None
    else:
        conn_str, is_memory = _resolve_sqlite_conn_string(
            cfg,
            db_path=db_path,
            default_filename=sqlite_filename,
        )
        try:
            resource = await stack.enter_async_context(sqlite_factory(conn_str))
            await _configure_sqlite_async(resource.conn, is_memory=is_memory)
            await resource.setup()
        except Exception:
            await stack.aclose()
            raise

    async with stack:
        yield resource


@contextmanager
def open_checkpointer(
    *,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    sqlite_filename: str = DEFAULT_CHECKPOINTS_DB_NAME,
) -> Iterator[BaseCheckpointSaver[Any]]:
    """同步上下文管理式检查点（Checkpointer）工厂。

    Args:
        settings: 可选只读环境配置快照。
        db_path: 可选本地 SQLite 覆盖路径（支持 `":memory:"`），便于测试隔离。
        sqlite_filename: 本地回退时的默认 SQLite 文件名，默认 `checkpoints.sqlite`。

    Yields:
        已完成幂等 `.setup()` 的 `SqliteSaver` 或 `PostgresSaver`。
    """
    cfg = settings or get_settings()
    with _open_sync_storage(
        cfg=cfg,
        resource_label="检查点（Checkpointer）",
        db_path=db_path,
        sqlite_filename=sqlite_filename,
        postgres_factory=PostgresSaver.from_conn_string,
        sqlite_factory=SqliteSaver.from_conn_string,
    ) as saver:
        yield saver


@asynccontextmanager
async def open_async_checkpointer(
    *,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    sqlite_filename: str = DEFAULT_CHECKPOINTS_DB_NAME,
) -> AsyncIterator[BaseCheckpointSaver[Any]]:
    """异步上下文管理式检查点（Checkpointer）工厂。"""
    cfg = settings or get_settings()
    async with _open_async_storage(
        cfg=cfg,
        resource_label="异步检查点（Checkpointer）",
        db_path=db_path,
        sqlite_filename=sqlite_filename,
        postgres_factory=AsyncPostgresSaver.from_conn_string,
        sqlite_factory=AsyncSqliteSaver.from_conn_string,
    ) as saver:
        yield saver


@contextmanager
def open_store(
    *,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    sqlite_filename: str = DEFAULT_STORE_DB_NAME,
    embeddings: Embeddings | None = None,
    embedding_dims: int | None = None,
    index_fields: Sequence[str] | None = None,
    index: IndexConfig | None = None,
) -> Iterator[BaseStore]:
    """同步上下文管理式长期记忆存储（Memory Store）工厂。

    默认 `index=None`（零隐式远端嵌入开销的轻量 KV 模式）；传入 `embeddings` 或显式 `index`
    即自动启用本地 `sqlite-vec` 或外部 PostgreSQL `pgvector` 语义检索。
    """
    cfg = settings or get_settings()
    resolved_index = _resolve_index_config(
        cfg,
        embeddings=embeddings,
        embedding_dims=embedding_dims,
        index_fields=index_fields,
        index=index,
    )
    with _open_sync_storage(
        cfg=cfg,
        resource_label="长期记忆存储（Memory Store）",
        db_path=db_path,
        sqlite_filename=sqlite_filename,
        postgres_factory=lambda uri: PostgresStore.from_conn_string(
            uri,
            index=resolved_index,  # type: ignore[arg-type]
        ),
        sqlite_factory=lambda conn: SqliteStore.from_conn_string(
            conn,
            index=resolved_index,  # type: ignore[arg-type]
        ),
    ) as store:
        yield store


@asynccontextmanager
async def open_async_store(
    *,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
    sqlite_filename: str = DEFAULT_STORE_DB_NAME,
    embeddings: Embeddings | None = None,
    embedding_dims: int | None = None,
    index_fields: Sequence[str] | None = None,
    index: IndexConfig | None = None,
) -> AsyncIterator[BaseStore]:
    """异步上下文管理式长期记忆存储（Memory Store）工厂。"""
    cfg = settings or get_settings()
    resolved_index = _resolve_index_config(
        cfg,
        embeddings=embeddings,
        embedding_dims=embedding_dims,
        index_fields=index_fields,
        index=index,
    )
    async with _open_async_storage(
        cfg=cfg,
        resource_label="异步长期记忆存储（Memory Store）",
        db_path=db_path,
        sqlite_filename=sqlite_filename,
        postgres_factory=lambda uri: AsyncPostgresStore.from_conn_string(
            uri,
            index=resolved_index,  # type: ignore[arg-type]
        ),
        sqlite_factory=lambda conn: AsyncSqliteStore.from_conn_string(
            conn,
            index=resolved_index,  # type: ignore[arg-type]
        ),
    ) as store:
        yield store


# endregion storage-factory
