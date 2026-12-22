"""双模检查点与长期记忆存储工厂（Storage Factory）测试。

默认全部离线确定性运行（隔离宿主机环境变量并使用临时目录，不污染 .local-data）；
外部 PostgreSQL 在线集成测试标记 @pytest.mark.live 并受 LIVE_TEST_ENABLE_STORAGE=true 双重守卫。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from pathlib import Path
from typing import TypedDict

import pytest
from langgraph.graph import START, StateGraph

from langchain_learning import (
    DeterministicEmbeddings,
    Settings,
    StorageConnectionError,
    get_settings,
    open_async_checkpointer,
    open_async_store,
    open_checkpointer,
    open_store,
    resolve_storage_backend,
)
from langchain_learning.redaction import REDACTED_SECRET

_STORAGE_ENV_VARS = (
    "STORAGE_BACKEND_MODE",
    "STORAGE_LOCAL_DIR",
    "POSTGRES_URI",
    "LIVE_TEST_ENABLE_STORAGE",
    "REDACT_EXTRA_SECRETS",
)


@pytest.fixture(autouse=True)
def isolated_storage_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """隔离宿主机存储相关环境变量（对 @pytest.mark.live 用例自动豁免）。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _STORAGE_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


class _CounterState(TypedDict):
    count: int


def _build_counter_graph(checkpointer: object) -> object:
    def _inc(state: _CounterState) -> _CounterState:
        return {"count": state["count"] + 1}

    return (
        StateGraph(_CounterState)
        .add_node("inc", _inc)
        .add_edge(START, "inc")
        .compile(checkpointer=checkpointer)
    )


def test_resolve_storage_backend_respects_env_contract(tmp_path: Path) -> None:
    """验证默认留空回退本地 SQLite，配置 URI 选 Postgres，local 模式强制覆盖为 SQLite。"""
    local_default = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    assert resolve_storage_backend(local_default) == "sqlite"

    pg_auto = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        STORAGE_LOCAL_DIR=tmp_path,
        POSTGRES_URI="postgresql://user:mock-pass@127.0.0.1:5432/demo",
    )
    assert resolve_storage_backend(pg_auto) == "postgres"

    pg_forced_local = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="local",
        STORAGE_LOCAL_DIR=tmp_path,
        POSTGRES_URI="postgresql://user:mock-pass@127.0.0.1:5432/demo",
    )
    assert resolve_storage_backend(pg_forced_local) == "sqlite"


def test_open_checkpointer_local_sqlite_roundtrip_and_wal(tmp_path: Path) -> None:
    """验证同步本地 Checkpointer 自动建目录、落盘独立 checkpoints.sqlite、开启 WAL 并持久化快照。"""
    local_dir = tmp_path / "storage"
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=local_dir)
    config = {"configurable": {"thread_id": "lab-test-thread-1"}}

    with open_checkpointer(settings=settings) as cp:
        graph = _build_counter_graph(cp)
        result = graph.invoke({"count": 1}, config=config)
        assert result == {"count": 2}
        snapshot = graph.get_state(config)
        assert snapshot.values == {"count": 2}

    db_file = local_dir / "checkpoints.sqlite"
    assert db_file.exists()
    with sqlite3.connect(db_file) as conn:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert str(journal_mode).lower() == "wal"

    # 重新打开同一本地文件，验证跨会话持久化状态完整恢复
    with open_checkpointer(settings=settings) as cp_reopened:
        graph_reopened = _build_counter_graph(cp_reopened)
        restored = graph_reopened.get_state(config)
        assert restored.values == {"count": 2}


async def test_open_async_checkpointer_local_sqlite_roundtrip(tmp_path: Path) -> None:
    """验证异步本地 Checkpointer 支持 LangGraph ainvoke 与跨上下文恢复。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    config = {"configurable": {"thread_id": "lab-test-async-1"}}

    async with open_async_checkpointer(settings=settings) as cp:
        graph = _build_counter_graph(cp)
        result = await graph.ainvoke({"count": 10}, config=config)
        assert result == {"count": 11}

    async with open_async_checkpointer(settings=settings) as cp_reopened:
        graph_reopened = _build_counter_graph(cp_reopened)
        restored = await graph_reopened.aget_state(config)
        assert restored.values == {"count": 11}


def test_open_store_local_sqlite_kv_and_separate_wal_file(tmp_path: Path) -> None:
    """验证同步 Store 默认零向量开销纯 KV 模式、落盘独立 store.sqlite 并开启 WAL。"""
    local_dir = tmp_path / "storage"
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=local_dir)
    ns = ("lc_learn", "test", "team", "platform")

    with open_store(settings=settings) as store:
        store.put(ns, "pkg_manager", {"rule": "统一使用 uv 管理依赖"})
        item = store.get(ns, "pkg_manager")
        assert item is not None
        assert item.value["rule"] == "统一使用 uv 管理依赖"

    store_file = local_dir / "store.sqlite"
    assert store_file.exists()
    assert not (local_dir / "checkpoints.sqlite").exists()
    with sqlite3.connect(store_file) as conn:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert str(journal_mode).lower() == "wal"


def test_open_store_local_sqlite_vec_semantic_search_and_validation(tmp_path: Path) -> None:
    """验证同步 Store 注入 DeterministicEmbeddings 后自动启用 sqlite-vec 语义检索并校验参数冲突。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    embeddings = DeterministicEmbeddings(dimensions=16)
    ns = ("lc_learn", "test", "user", "alice", "preferences")

    with open_store(
        settings=settings,
        embeddings=embeddings,
        index_fields=["text"],
    ) as store:
        store.put(ns, "p1", {"text": "代码评审优先指出并发锁与幂等问题"})
        store.put(ns, "p2", {"text": "Python 依赖管理强制使用 uv 与 ruff"})
        hits = store.search(ns, query="代码评审优先指出并发锁与幂等问题", limit=2)
        assert len(hits) == 2
        assert hits[0].key == "p1"
        assert hits[0].score is not None

    with (
        pytest.raises(ValueError, match="index"),
        open_store(
            settings=settings,
            embeddings=embeddings,
            index={"dims": 16, "embed": embeddings},
        ),
    ):
        pass

    with (
        pytest.raises(ValueError, match="index"),
        open_store(
            settings=settings,
            index_fields=["text"],
            index={"dims": 16, "embed": embeddings},
        ),
    ):
        pass


async def test_open_async_store_local_sqlite_kv_default(tmp_path: Path) -> None:
    """验证异步 Store 默认纯 KV（index=None）读写闭环与独立 WAL 文件落盘。"""
    local_dir = tmp_path / "async_kv"
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=local_dir)
    ns = ("lc_learn", "test", "team", "async_kv")

    async with open_async_store(settings=settings) as store:
        await store.aput(ns, "lint_rule", {"tool": "ruff"})
        item = await store.aget(ns, "lint_rule")
        assert item is not None
        assert item.value == {"tool": "ruff"}

    store_file = local_dir / "store.sqlite"
    assert store_file.exists()
    with sqlite3.connect(store_file) as conn:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert str(journal_mode).lower() == "wal"


async def test_open_async_store_local_sqlite_vec_semantic_search(tmp_path: Path) -> None:
    """验证异步 Store 支持 sqlite-vec 向量索引写入、语义检索与跨上下文持久恢复。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    embeddings = DeterministicEmbeddings(dimensions=16)
    ns = ("lc_learn", "test", "user", "bob", "episodes")

    async with open_async_store(settings=settings, embeddings=embeddings) as store:
        await store.aput(ns, "ep1", {"summary": "连接池耗尽导致下单接口超时"})
        await store.aput(ns, "ep2", {"summary": "Redis 热点 Key 击穿限流方案"})
        hits = await store.asearch(ns, query="连接池耗尽导致下单接口超时", limit=2)
        assert len(hits) == 2
        assert hits[0].key == "ep1"

    # 重新打开并校验跨会话持久存在
    async with open_async_store(settings=settings, embeddings=embeddings) as reopened:
        saved = await reopened.aget(ns, "ep1")
        assert saved is not None
        assert "连接池耗尽" in saved.value["summary"]


def test_local_mode_overrides_configured_postgres_uri_and_supports_memory(tmp_path: Path) -> None:
    """验证 STORAGE_BACKEND_MODE=local 忽略已填 POSTGRES_URI 回退本地，且支持 :memory: 路径。"""
    settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="local",
        STORAGE_LOCAL_DIR=tmp_path,
        POSTGRES_URI="postgresql://admin:mock-pg-secret@203.0.113.9:5432/prod_db",
    )

    with open_checkpointer(settings=settings, db_path=":memory:") as cp:
        graph = _build_counter_graph(cp)
        out = graph.invoke({"count": 5}, config={"configurable": {"thread_id": "mem-1"}})
        assert out == {"count": 6}

    with open_store(settings=settings, db_path=":memory:") as store:
        store.put(("mem",), "k", {"ok": True})
        assert store.get(("mem",), "k") is not None


def test_postgres_unreachable_and_bad_uri_fail_fast_with_redaction(tmp_path: Path) -> None:
    """验证 auto 模式下不可达或错误外部 POSTGRES_URI 立即 Fail-Fast 且严禁泄露密码或外部 IP。"""
    secret_pw = "mock-super-secret-pg-999"
    external_ip = "203.0.113.9"

    # 1. 真实 TCP 不可达回环端口（毫秒级连接拒绝）
    unreachable_uri = f"postgresql://admin:{secret_pw}@127.0.0.1:1/demo?connect_timeout=2"
    unreachable_settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        STORAGE_LOCAL_DIR=tmp_path,
        POSTGRES_URI=unreachable_uri,
    )
    with (
        pytest.raises(StorageConnectionError) as cp_exc,
        open_checkpointer(settings=unreachable_settings),
    ):
        pass
    cp_msg = str(cp_exc.value)
    assert cp_exc.value.__cause__ is None
    assert secret_pw not in cp_msg
    assert unreachable_uri not in cp_msg

    # 2. 携带明文密码与非回环 IP 的非法连接串（psycopg 报错会回显整个连接串，实测验证脱敏滤镜生效）
    bad_uri = f"pgbad://admin:{secret_pw}@{external_ip}:5432/demo"
    bad_settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        STORAGE_LOCAL_DIR=tmp_path,
        POSTGRES_URI=bad_uri,
    )
    with pytest.raises(StorageConnectionError) as store_exc, open_store(settings=bad_settings):
        pass
    store_msg = str(store_exc.value)
    assert store_exc.value.__cause__ is None
    assert secret_pw not in store_msg
    assert external_ip not in store_msg
    assert bad_uri not in store_msg
    assert (
        REDACTED_SECRET in store_msg
        or "<EXTERNAL_IP>" in store_msg
        or "<EXTERNAL_HOST>" in store_msg
    )


def test_user_exception_inside_context_is_not_swallowed(tmp_path: Path) -> None:
    """验证业务代码块内部异常原样透传，不被存储工厂误包为 StorageConnectionError。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)

    with pytest.raises(KeyError, match="business-boom"), open_checkpointer(settings=settings):
        raise KeyError("business-boom")


async def test_async_postgres_guards_windows_proactor_event_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证异步 PostgreSQL 工厂检测到 ProactorEventLoop 时显式报错并给出 SelectorEventLoop 指引。"""
    pg_settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        STORAGE_LOCAL_DIR=tmp_path,
        POSTGRES_URI="postgresql://admin:mock-pg-secret@127.0.0.1:1/demo?connect_timeout=2",
    )

    if sys.platform != "win32":

        class _FakeProactorEventLoop:
            pass

        monkeypatch.setattr(asyncio, "get_running_loop", _FakeProactorEventLoop)

    with pytest.raises(StorageConnectionError, match="SelectorEventLoop") as cp_exc:
        async with open_async_checkpointer(settings=pg_settings):
            pass
    assert "mock-pg-secret" not in str(cp_exc.value)

    with pytest.raises(StorageConnectionError, match="SelectorEventLoop") as store_exc:
        async with open_async_store(settings=pg_settings):
            pass
    assert "mock-pg-secret" not in str(store_exc.value)


def test_async_postgres_fail_fast_with_redaction_under_selector_loop(tmp_path: Path) -> None:
    """验证在兼容的 SelectorEventLoop 下，异步 PostgreSQL 不可达时同样脱敏 Fail-Fast。"""
    secret_pw = "mock-async-secret-777"
    bad_uri = f"pgbad://admin:{secret_pw}@203.0.113.10:5432/demo"
    pg_settings = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        STORAGE_LOCAL_DIR=tmp_path,
        POSTGRES_URI=bad_uri,
    )

    async def _run() -> None:
        with pytest.raises(StorageConnectionError) as cp_exc:
            async with open_async_checkpointer(settings=pg_settings):
                pass
        assert cp_exc.value.__cause__ is None
        assert secret_pw not in str(cp_exc.value)
        assert "203.0.113.10" not in str(cp_exc.value)
        assert REDACTED_SECRET in str(cp_exc.value)

        with pytest.raises(StorageConnectionError) as store_exc:
            async with open_async_store(settings=pg_settings):
                pass
        assert store_exc.value.__cause__ is None
        assert secret_pw not in str(store_exc.value)
        assert "203.0.113.10" not in str(store_exc.value)
        assert REDACTED_SECRET in str(store_exc.value)

    asyncio.run(_run(), loop_factory=asyncio.SelectorEventLoop)


@pytest.mark.live
def test_live_postgres_checkpointer_and_pgvector_store_roundtrip() -> None:
    """真网验证外部 PostgreSQL 同步/异步检查点与 pgvector 语义检索（受双重开关守卫）。"""
    cfg = get_settings()
    if not cfg.live_test_enable_storage or resolve_storage_backend(cfg) != "postgres":
        pytest.skip("需要同时开启 LIVE_TEST_ENABLE_STORAGE=true 且配置 POSTGRES_URI。")

    ns = ("lc_learn", "live_test", "shared_storage")
    thread_cfg = {"configurable": {"thread_id": "lc-learn-live-storage-smoke"}}

    with open_checkpointer(settings=cfg) as cp:
        graph = _build_counter_graph(cp)
        out = graph.invoke({"count": 1}, config=thread_cfg)
        assert out["count"] >= 2

    with open_store(
        settings=cfg,
        embeddings=DeterministicEmbeddings(dimensions=16),
    ) as store:
        store.put(ns, "smoke_item", {"text": "pgvector 语义检索冒烟验证"})
        hits = store.search(ns, query="pgvector 语义检索", limit=1)
        assert hits and hits[0].key == "smoke_item"
        store.delete(ns, "smoke_item")

    async def _verify_async() -> None:
        async_cfg = {"configurable": {"thread_id": "lc-learn-live-storage-async-smoke"}}
        async with open_async_checkpointer(settings=cfg) as acp:
            graph = _build_counter_graph(acp)
            out = await graph.ainvoke({"count": 3}, config=async_cfg)
            assert out["count"] >= 4

        async with open_async_store(
            settings=cfg,
            embeddings=DeterministicEmbeddings(dimensions=16),
        ) as astore:
            await astore.aput(ns, "smoke_async_item", {"text": "异步 pgvector 语义检索验证"})
            hits = await astore.asearch(ns, query="异步 pgvector 语义检索", limit=1)
            assert hits and hits[0].key == "smoke_async_item"
            await astore.adelete(ns, "smoke_async_item")

    asyncio.run(_verify_async(), loop_factory=asyncio.SelectorEventLoop)
