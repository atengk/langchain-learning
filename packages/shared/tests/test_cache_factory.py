"""双模 Redis 8 缓存、滑动窗口限流与幂等锁工厂测试。

默认全部离线确定性运行（隔离宿主机环境变量，零网络依赖）；
外部 Redis 8 在线集成测试标记 @pytest.mark.live 并受 LIVE_TEST_ENABLE_STORAGE=true 双重守卫，
退出时仅清理自身临时前缀键，严禁调用 FLUSHALL / FLUSHDB / CONFIG。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import asyncio
import time
import uuid

import pytest

from langchain_learning import (
    AsyncCacheBackend,
    AsyncRedisCacheBackend,
    CacheBackend,
    IdempotencyRecord,
    InMemoryCacheBackend,
    RateLimitResult,
    RedisCacheBackend,
    Settings,
    StorageConnectionError,
    get_settings,
    open_async_cache_backend,
    open_cache_backend,
    resolve_cache_backend,
    resolve_redis_key,
)
from langchain_learning.redaction import REDACTED_SECRET

_CACHE_ENV_VARS = (
    "STORAGE_BACKEND_MODE",
    "REDIS_URL",
    "REDIS_KEY_PREFIX",
    "LIVE_TEST_ENABLE_STORAGE",
    "REDACT_EXTRA_SECRETS",
)


@pytest.fixture(autouse=True)
def isolated_cache_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """隔离宿主机缓存相关环境变量（对 @pytest.mark.live 用例自动豁免）。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _CACHE_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def test_resolve_cache_backend_respects_env_contract() -> None:
    """验证留空或空白 REDIS_URL 回退内存，auto+URI 选 redis，local 模式强制回退内存。"""
    default_cfg = Settings(_env_file=None)
    assert resolve_cache_backend(default_cfg) == "memory"

    blank_cfg = Settings(_env_file=None, REDIS_URL="   ")
    assert resolve_cache_backend(blank_cfg) == "memory"

    redis_auto = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        REDIS_URL="redis://:mock-pass@127.0.0.1:6379/0",
    )
    assert resolve_cache_backend(redis_auto) == "redis"

    redis_forced_local = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="local",
        REDIS_URL="redis://:mock-pass@127.0.0.1:6379/0",
    )
    assert resolve_cache_backend(redis_forced_local) == "memory"


def test_resolve_redis_key_enforces_idempotent_prefix_and_rejects_invalid_keys() -> None:
    """验证所有键强制幂等拼接 REDIS_KEY_PREFIX，并拦截空白、通配符或非法前缀。"""
    cfg = Settings(_env_file=None, REDIS_KEY_PREFIX="lc_learn:")
    assert resolve_redis_key("resp:req-1", settings=cfg) == "lc_learn:resp:req-1"
    # 已携带相同前缀时保持幂等，不重复拼接
    assert resolve_redis_key("lc_learn:resp:req-1", settings=cfg) == "lc_learn:resp:req-1"

    custom_cfg = Settings(_env_file=None, REDIS_KEY_PREFIX="team_a:")
    assert resolve_redis_key("tenant/42", settings=custom_cfg) == "team_a:tenant/42"
    assert resolve_redis_key("tenant/42", prefix="override:") == "override:tenant/42"

    for invalid_key in (
        "",
        "   ",
        "lc_learn:",
        "bad key",
        "bad*glob",
        "bad?char",
        "bad[0]",
        "bad\nline",
        "bad;semi",
    ):
        with pytest.raises(ValueError, match="键"):
            resolve_redis_key(invalid_key, settings=cfg)

    for invalid_prefix in ("", "   ", "bad prefix:", "bad*:", ":leading"):
        bad_cfg = Settings(_env_file=None, REDIS_KEY_PREFIX=invalid_prefix)
        with pytest.raises(ValueError, match="前缀"):
            resolve_redis_key("resp:1", settings=bad_cfg)


def test_in_memory_cache_json_ttl_and_isolation_with_deterministic_clock() -> None:
    """验证进程内内存后端的 JSON 键值读写、TTL 过期、删除与防外部原地篡改隔离。"""
    now = [100.0]
    cfg = Settings(_env_file=None, REDIS_KEY_PREFIX="mem_test:")
    backend = InMemoryCacheBackend(settings=cfg, clock=lambda: now[0])

    assert isinstance(backend, CacheBackend)
    assert backend.backend_name == "memory"
    assert backend.ping() is True
    assert backend.get_json("resp:1") is None

    payload = {"answer": "请先检查连接池水位", "items": [1, 2]}
    backend.set_json("resp:1", payload, ttl_seconds=10.0)
    # 修改入参对象不应污染已缓存数据
    payload["items"].append(999)
    assert backend.get_json("resp:1") == {"answer": "请先检查连接池水位", "items": [1, 2]}
    # 传入已带前缀的键应幂等命中同一槽位
    assert backend.get_json("mem_test:resp:1") == {"answer": "请先检查连接池水位", "items": [1, 2]}

    now[0] = 109.9
    assert backend.get_json("resp:1") is not None

    now[0] = 110.0
    assert backend.get_json("resp:1") is None
    # 已过期键执行 delete 必须与 Redis DEL 一致返回 False
    assert backend.delete("resp:1") is False

    backend.set_json("resp:persist", {"ok": True})
    assert backend.delete("resp:persist") is True
    assert backend.delete("resp:persist") is False

    for bad_ttl in (0, -1.0, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="ttl_seconds"):
            backend.set_json("resp:bad", {"x": 1}, ttl_seconds=bad_ttl)


def test_redis_cache_backend_handles_bytes_responses_when_decode_responses_false() -> None:
    """验证直接传入 decode_responses=False 的 Redis 客户端时 bytes 载荷也能正确解码。"""

    class _BytesFakeRedis:
        def __init__(self) -> None:
            self._data: dict[str, bytes] = {}

        def ping(self) -> bool:
            return True

        def set(self, key: str, value: str, *, nx: bool = False, px: int | None = None) -> bool:
            _ = px
            if nx and key in self._data:
                return False
            self._data[key] = value.encode("utf-8")
            return True

        def get(self, key: str) -> bytes | None:
            return self._data.get(key)

        def delete(self, key: str) -> int:
            return 1 if self._data.pop(key, None) is not None else 0

        def close(self) -> None:
            pass

    cfg = Settings(_env_file=None, REDIS_KEY_PREFIX="bytes_test:")
    backend = RedisCacheBackend(_BytesFakeRedis(), settings=cfg)  # type: ignore[arg-type]
    backend.set_json("item", {"k": "中文"})
    assert backend.get_json("item") == {"k": "中文"}
    assert backend.acquire_idempotency("req-bytes", ttl_seconds=10.0) is True
    rec = backend.get_idempotency("req-bytes")
    assert rec is not None and rec.status == "in_progress"


def test_in_memory_sliding_window_rate_limit_exact_semantics() -> None:
    """验证滑动窗口限流的 allowed/limit/remaining/retry_after_seconds 与窗口滑动恢复。"""
    now = [1000.0]
    cfg = Settings(_env_file=None, REDIS_KEY_PREFIX="rl_test:")
    backend = InMemoryCacheBackend(settings=cfg, clock=lambda: now[0])

    r1 = backend.check_rate_limit("tenant-a", limit=2, window_seconds=10.0)
    assert isinstance(r1, RateLimitResult)
    assert r1 == RateLimitResult(allowed=True, limit=2, remaining=1, retry_after_seconds=0.0)

    now[0] = 1002.0
    r2 = backend.check_rate_limit("tenant-a", limit=2, window_seconds=10.0)
    assert r2 == RateLimitResult(allowed=True, limit=2, remaining=0, retry_after_seconds=0.0)

    now[0] = 1003.5
    r3 = backend.check_rate_limit("tenant-a", limit=2, window_seconds=10.0)
    assert r3.allowed is False
    assert r3.limit == 2
    assert r3.remaining == 0
    assert r3.retry_after_seconds == pytest.approx(6.5, abs=0.01)

    # 不同租户桶互不干扰
    other = backend.check_rate_limit("tenant-b", limit=2, window_seconds=10.0)
    assert other.allowed is True
    assert other.remaining == 1

    # 最早一条记录（t=1000.0）在 t=1010.0 滑出窗口后立即恢复 1 个配额
    now[0] = 1010.0
    r4 = backend.check_rate_limit("tenant-a", limit=2, window_seconds=10.0)
    assert r4 == RateLimitResult(allowed=True, limit=2, remaining=0, retry_after_seconds=0.0)

    with pytest.raises(ValueError, match="limit"):
        backend.check_rate_limit("tenant-a", limit=0, window_seconds=10.0)
    for bad_window in (-1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="window_seconds"):
            backend.check_rate_limit("tenant-a", limit=2, window_seconds=bad_window)

    # 滑动窗口整体过期后 delete 必须返回 False（与 Redis PEXPIRE + DEL 语义对等）
    now[0] = 1025.0
    assert backend.delete("ratelimit:tenant-a") is False


def test_in_memory_idempotency_lock_lifecycle_and_ttl_expiry() -> None:
    """验证幂等防重锁从抢锁 in_progress、并发冲突、完成态 completed 回放到过期重入全闭环。"""
    now = [500.0]
    cfg = Settings(_env_file=None, REDIS_KEY_PREFIX="idem_test:")
    backend = InMemoryCacheBackend(settings=cfg, clock=lambda: now[0])

    assert backend.get_idempotency("req-001") is None
    assert backend.acquire_idempotency("req-001", ttl_seconds=30.0) is True
    # 同一键在未过期前重复抢锁必须返回 False
    assert backend.acquire_idempotency("req-001", ttl_seconds=30.0) is False

    in_prog = backend.get_idempotency("req-001")
    assert isinstance(in_prog, IdempotencyRecord)
    assert in_prog.status == "in_progress"
    assert in_prog.payload is None

    completed = backend.complete_idempotency(
        "req-001",
        {"ticket_id": "INC-2026", "status": "ok"},
        ttl_seconds=60.0,
    )
    assert completed.status == "completed"
    assert completed.payload == {"ticket_id": "INC-2026", "status": "ok"}

    replayed = backend.get_idempotency("req-001")
    assert replayed == completed
    assert backend.acquire_idempotency("req-001", ttl_seconds=30.0) is False

    # TTL 过期后重新允许抢锁
    now[0] = 560.1
    assert backend.get_idempotency("req-001") is None
    assert backend.acquire_idempotency("req-001", ttl_seconds=30.0) is True


def test_open_cache_backend_local_fallback_and_exception_propagation() -> None:
    """验证同步上下文在留空或 local 模式回退内存实现、TTL 生效且不吞掉业务异常。"""
    local_override = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="local",
        REDIS_URL="redis://:mock-secret@203.0.113.9:6379/0",
    )

    with open_cache_backend(settings=local_override) as cache:
        assert isinstance(cache, InMemoryCacheBackend)
        cache.set_json("short", {"v": 1}, ttl_seconds=0.05)
        assert cache.get_json("short") == {"v": 1}
        time.sleep(0.08)
        assert cache.get_json("short") is None

    with pytest.raises(KeyError, match="biz-error"), open_cache_backend(settings=local_override):
        raise KeyError("biz-error")


async def test_open_async_cache_backend_local_fallback_full_primitives() -> None:
    """验证异步上下文在内存回退模式下完整提供 JSON 缓存、限流与幂等锁且与同步语义对等。"""
    settings = Settings(_env_file=None, REDIS_KEY_PREFIX="async_mem:")

    async with open_async_cache_backend(settings=settings) as cache:
        assert isinstance(cache, AsyncCacheBackend)
        assert cache.backend_name == "memory"
        assert await cache.ping() is True

        await cache.set_json("k1", {"msg": "hello"}, ttl_seconds=0.06)
        assert await cache.get_json("k1") == {"msg": "hello"}
        await asyncio.sleep(0.09)
        assert await cache.get_json("k1") is None

        first = await cache.check_rate_limit("u1", limit=1, window_seconds=1.0)
        second = await cache.check_rate_limit("u1", limit=1, window_seconds=1.0)
        assert first.allowed is True
        assert first.remaining == 0
        assert second.allowed is False
        assert second.retry_after_seconds > 0

        assert await cache.acquire_idempotency("idem-1", ttl_seconds=10.0) is True
        assert await cache.acquire_idempotency("idem-1", ttl_seconds=10.0) is False
        in_prog = await cache.get_idempotency("idem-1")
        assert in_prog is not None and in_prog.status == "in_progress"
        done = await cache.complete_idempotency("idem-1", {"ok": True}, ttl_seconds=10.0)
        assert done.status == "completed"
        assert (await cache.get_idempotency("idem-1")) == done
        assert await cache.delete("idempotency:idem-1") is True
        assert await cache.get_idempotency("idem-1") is None

    with pytest.raises(RuntimeError, match="async-biz-error"):
        async with open_async_cache_backend(settings=settings):
            raise RuntimeError("async-biz-error")


def test_external_redis_fail_fast_with_redaction_sync() -> None:
    """验证 auto 模式下不可达或非法外部 REDIS_URL 立即脱敏 Fail-Fast 且切断原始异常链。"""
    secret_pw = "mock-redis-pass-999"
    external_ip = "203.0.113.11"

    unreachable_uri = f"redis://:{secret_pw}@127.0.0.1:1/0"
    unreachable_cfg = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        REDIS_URL=unreachable_uri,
    )
    with (
        pytest.raises(StorageConnectionError) as exc_info,
        open_cache_backend(settings=unreachable_cfg, socket_timeout_seconds=1.0),
    ):
        pass
    msg = str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert secret_pw not in msg
    assert unreachable_uri not in msg

    bad_uri = f"redisbad://admin:{secret_pw}@{external_ip}:6379/0"
    bad_cfg = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        REDIS_URL=bad_uri,
    )
    with (
        pytest.raises(StorageConnectionError) as bad_exc,
        open_cache_backend(settings=bad_cfg, socket_timeout_seconds=1.0),
    ):
        pass
    bad_msg = str(bad_exc.value)
    assert bad_exc.value.__cause__ is None
    assert secret_pw not in bad_msg
    assert external_ip not in bad_msg
    assert bad_uri not in bad_msg
    assert REDACTED_SECRET in bad_msg or "<EXTERNAL_IP>" in bad_msg or "<EXTERNAL_HOST>" in bad_msg


async def test_external_redis_fail_fast_with_redaction_async() -> None:
    """验证异步外部 Redis 不可达或非法 URI 时同样立即经脱敏后抛出 StorageConnectionError。"""
    secret_pw = "mock-async-redis-888"
    external_ip = "203.0.113.12"

    unreachable_cfg = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        REDIS_URL=f"redis://:{secret_pw}@127.0.0.1:1/0",
    )
    with pytest.raises(StorageConnectionError) as exc_info:
        async with open_async_cache_backend(settings=unreachable_cfg, socket_timeout_seconds=1.0):
            pass
    msg = str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert secret_pw not in msg

    bad_cfg = Settings(
        _env_file=None,
        STORAGE_BACKEND_MODE="auto",
        REDIS_URL=f"redisbad://admin:{secret_pw}@{external_ip}:6379/0",
    )
    with pytest.raises(StorageConnectionError) as bad_exc:
        async with open_async_cache_backend(settings=bad_cfg, socket_timeout_seconds=1.0):
            pass
    bad_msg = str(bad_exc.value)
    assert bad_exc.value.__cause__ is None
    assert secret_pw not in bad_msg
    assert external_ip not in bad_msg


@pytest.mark.live
async def test_live_external_redis8_sync_and_async_primitives() -> None:
    """真网验证外部 Redis 8 同步/异步缓存、Lua 滑动窗口限流与幂等锁（受双重开关守卫）。"""
    cfg = get_settings()
    if not cfg.live_test_enable_storage or resolve_cache_backend(cfg) != "redis":
        pytest.skip("需要同时开启 LIVE_TEST_ENABLE_STORAGE=true 且配置 REDIS_URL。")

    temp_prefix = f"{cfg.redis_key_prefix}live_smoke_{uuid.uuid4().hex[:8]}:"

    # 1. 同步外部 Redis 8 验证
    with open_cache_backend(settings=cfg, key_prefix=temp_prefix) as cache:
        assert isinstance(cache, RedisCacheBackend)
        assert cache.backend_name == "redis"
        assert cache.ping() is True
        try:
            cache.set_json("kv:sync", {"hello": "redis8"}, ttl_seconds=0.3)
            assert cache.get_json("kv:sync") == {"hello": "redis8"}
            time.sleep(0.4)
            assert cache.get_json("kv:sync") is None

            r1 = cache.check_rate_limit("tenant-sync", limit=2, window_seconds=0.5)
            r2 = cache.check_rate_limit("tenant-sync", limit=2, window_seconds=0.5)
            r3 = cache.check_rate_limit("tenant-sync", limit=2, window_seconds=0.5)
            assert r1.allowed is True and r1.remaining == 1
            assert r2.allowed is True and r2.remaining == 0
            assert r3.allowed is False and r3.retry_after_seconds > 0
            time.sleep(0.6)
            r4 = cache.check_rate_limit("tenant-sync", limit=2, window_seconds=0.5)
            assert r4.allowed is True

            assert cache.acquire_idempotency("req-sync", ttl_seconds=10.0) is True
            assert cache.acquire_idempotency("req-sync", ttl_seconds=10.0) is False
            in_prog = cache.get_idempotency("req-sync")
            assert in_prog is not None and in_prog.status == "in_progress"
            completed = cache.complete_idempotency("req-sync", {"result": 42}, ttl_seconds=10.0)
            assert completed.status == "completed"
            assert cache.get_idempotency("req-sync") == completed
        finally:
            cache.delete("kv:sync")
            cache.delete("ratelimit:tenant-sync")
            cache.delete("idempotency:req-sync")

    # 2. 异步外部 Redis 8 验证
    async with open_async_cache_backend(settings=cfg, key_prefix=temp_prefix) as acache:
        assert isinstance(acache, AsyncRedisCacheBackend)
        assert acache.backend_name == "redis"
        assert await acache.ping() is True
        try:
            await acache.set_json("kv:async", {"mode": "async"}, ttl_seconds=0.3)
            assert await acache.get_json("kv:async") == {"mode": "async"}
            await asyncio.sleep(0.4)
            assert await acache.get_json("kv:async") is None

            ar1 = await acache.check_rate_limit("tenant-async", limit=1, window_seconds=0.5)
            ar2 = await acache.check_rate_limit("tenant-async", limit=1, window_seconds=0.5)
            assert ar1.allowed is True and ar1.remaining == 0
            assert ar2.allowed is False and ar2.retry_after_seconds > 0

            assert await acache.acquire_idempotency("req-async", ttl_seconds=10.0) is True
            assert await acache.acquire_idempotency("req-async", ttl_seconds=10.0) is False
            adone = await acache.complete_idempotency("req-async", {"ok": True}, ttl_seconds=10.0)
            assert adone.status == "completed"
            assert (await acache.get_idempotency("req-async")) == adone
        finally:
            await acache.delete("kv:async")
            await acache.delete("ratelimit:tenant-async")
            await acache.delete("idempotency:req-async")
