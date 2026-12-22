"""双模 Redis 8 缓存、滑动窗口限流与幂等锁工厂。

遵循 ADR-0001 与 ADR-0004 契约：
- 环境变量 `REDIS_URL` 留空或 `STORAGE_BACKEND_MODE=local` 时自动回退行为对等的进程内内存实现；
- 显式配置 `REDIS_URL` 且处于 `auto` 模式时直连外部 Redis 8 并立即 `PING` 探活，
  建连、超时或认证失败立即经 `redact_text` 脱敏并切断原始异常链后抛出 `StorageConnectionError`；
- 全部缓存、限流与幂等键强制经 `resolve_redis_key` 校验合法性并幂等拼接 `REDIS_KEY_PREFIX` 隔离，
  严禁调用任何 `FLUSHALL`、`FLUSHDB` 或 `CONFIG` 命令。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from typing import Any, Literal, Protocol, runtime_checkable

import redis as redis_sync
import redis.asyncio as redis_async
from pydantic import BaseModel, ConfigDict

from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text
from langchain_learning.storage import StorageConnectionError

CacheBackendKind = Literal["memory", "redis"]
IdempotencyStatus = Literal["in_progress", "completed"]

DEFAULT_REDIS_TIMEOUT_SECONDS = 5.0
DEFAULT_IDEMPOTENCY_LOCK_TTL_SECONDS = 300.0
DEFAULT_IDEMPOTENCY_RESULT_TTL_SECONDS = 3600.0

_VALID_REDIS_PREFIX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_VALID_REDIS_KEY_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")

# 单条原子 Lua 滑动窗口限流脚本（基于服务端 TIME + ZSET，无多副本时钟漂移与并发竞态）
_SLIDING_WINDOW_LUA = """
local limit = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local member = ARGV[3]

local t = redis.call('TIME')
local now_ms = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local window_start = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', window_start)
local count = redis.call('ZCARD', KEYS[1])

if count < limit then
    redis.call('ZADD', KEYS[1], now_ms, member)
    redis.call('PEXPIRE', KEYS[1], window_ms)
    return {1, limit - count - 1, 0}
else
    local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
    local retry_ms = window_ms
    if oldest and #oldest >= 2 then
        local oldest_ts = tonumber(oldest[2])
        retry_ms = math.max(1, (oldest_ts + window_ms) - now_ms)
    end
    redis.call('PEXPIRE', KEYS[1], window_ms)
    return {0, 0, retry_ms}
end
"""


# region cache-factory-models
class RateLimitResult(BaseModel):
    """滑动窗口限流判定结果。"""

    model_config = ConfigDict(frozen=True)

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: float


class IdempotencyRecord(BaseModel):
    """幂等防重锁状态记录。"""

    model_config = ConfigDict(frozen=True)

    key: str
    status: IdempotencyStatus
    payload: Any = None


@runtime_checkable
class CacheBackend(Protocol):
    """同步缓存、滑动窗口限流与幂等锁统一协议。"""

    @property
    def backend_name(self) -> CacheBackendKind: ...

    def ping(self) -> bool: ...

    def get_json(self, key: str) -> Any | None: ...

    def set_json(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float | None = None,
    ) -> None: ...

    def delete(self, key: str) -> bool: ...

    def check_rate_limit(
        self,
        bucket: str,
        *,
        limit: int,
        window_seconds: float,
    ) -> RateLimitResult: ...

    def acquire_idempotency(
        self,
        key: str,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_LOCK_TTL_SECONDS,
    ) -> bool: ...

    def complete_idempotency(
        self,
        key: str,
        payload: Any,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_RESULT_TTL_SECONDS,
    ) -> IdempotencyRecord: ...

    def get_idempotency(self, key: str) -> IdempotencyRecord | None: ...

    def close(self) -> None: ...


@runtime_checkable
class AsyncCacheBackend(Protocol):
    """异步缓存、滑动窗口限流与幂等锁统一协议。"""

    @property
    def backend_name(self) -> CacheBackendKind: ...

    async def ping(self) -> bool: ...

    async def get_json(self, key: str) -> Any | None: ...

    async def set_json(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float | None = None,
    ) -> None: ...

    async def delete(self, key: str) -> bool: ...

    async def check_rate_limit(
        self,
        bucket: str,
        *,
        limit: int,
        window_seconds: float,
    ) -> RateLimitResult: ...

    async def acquire_idempotency(
        self,
        key: str,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_LOCK_TTL_SECONDS,
    ) -> bool: ...

    async def complete_idempotency(
        self,
        key: str,
        payload: Any,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_RESULT_TTL_SECONDS,
    ) -> IdempotencyRecord: ...

    async def get_idempotency(self, key: str) -> IdempotencyRecord | None: ...

    async def aclose(self) -> None: ...


# endregion cache-factory-models


# region cache-factory-resolve
def resolve_cache_backend(settings: Settings | None = None) -> CacheBackendKind:
    """根据环境配置契约推导当前生效的缓存与限流后端。

    Args:
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。

    Returns:
        `"redis"`（`STORAGE_BACKEND_MODE=auto` 且已配置非空 `REDIS_URL`）或 `"memory"`。
    """
    cfg = settings or get_settings()
    if cfg.storage_backend_mode == "local":
        return "memory"
    if cfg.redis_url is not None and cfg.redis_url.get_secret_value().strip():
        return "redis"
    return "memory"


def _resolve_validated_prefix(
    *,
    settings: Settings | None = None,
    prefix: str | None = None,
) -> str:
    """解析并校验非空、无通配符与空白的 Redis 键前缀。"""
    raw_prefix = (settings or get_settings()).redis_key_prefix if prefix is None else prefix
    cleaned_prefix = raw_prefix.strip()
    if (
        not cleaned_prefix
        or raw_prefix != cleaned_prefix
        or not _VALID_REDIS_PREFIX_RE.match(cleaned_prefix)
    ):
        raise ValueError(
            f"REDIS_KEY_PREFIX 前缀 {raw_prefix!r} 非法："
            "不能为空或包含空白/通配符，且必须以字母或数字开头。"
        )
    return cleaned_prefix


def resolve_redis_key(
    key: str,
    *,
    settings: Settings | None = None,
    prefix: str | None = None,
) -> str:
    """校验业务键合法性并幂等拼接 `REDIS_KEY_PREFIX` 实现共享 Redis 逻辑隔离。

    Args:
        key: 业务键名（或已携带相同前缀的完整键名），禁止包含空白、控制字符或通配符。
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。
        prefix: 可选自定义键前缀；缺省时沿用 `settings.redis_key_prefix`。

    Returns:
        已带规范前缀的完整隔离键名。

    Raises:
        ValueError: 当前缀或键名为空、含非法字符或仅含前缀而缺少业务后缀时抛出。
    """
    resolved_prefix = _resolve_validated_prefix(settings=settings, prefix=prefix)
    cleaned = key.strip()
    if not cleaned or cleaned != key or not _VALID_REDIS_KEY_RE.match(cleaned):
        raise ValueError(
            f"Redis 键名 {key!r} 非法：不能为空或包含空白/通配符，仅允许字母、数字及 `._:/-`。"
        )

    if cleaned.startswith(resolved_prefix):
        suffix = cleaned.removeprefix(resolved_prefix)
        if not suffix:
            raise ValueError(f"Redis 键名 {key!r} 缺少前缀 {resolved_prefix!r} 之后的业务后缀。")
        return cleaned

    return f"{resolved_prefix}{cleaned}"


# endregion cache-factory-resolve


def _validate_positive_ttl(ttl_seconds: float | None, *, allow_none: bool) -> None:
    if ttl_seconds is None:
        if allow_none:
            return
        raise ValueError("ttl_seconds 不能为空且必须大于 0。")
    if isinstance(ttl_seconds, bool) or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
        raise ValueError("ttl_seconds 必须为大于 0 的有限数值。")


def _validate_rate_limit_args(limit: int, window_seconds: float) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("limit 必须为正整数。")
    if isinstance(window_seconds, bool) or not math.isfinite(window_seconds) or window_seconds <= 0:
        raise ValueError("window_seconds 必须为大于 0 的有限数值。")


def _to_ttl_ms(ttl_seconds: float) -> int:
    return max(1, math.ceil(float(ttl_seconds) * 1000.0))


def _resolve_namespaced_key(namespace: str, raw_key: str, *, prefix: str) -> str:
    """将业务键规整到独立子命名空间（如 `ratelimit:` / `idempotency:`），避免跨原语键冲突。"""
    prefixed = resolve_redis_key(raw_key, prefix=prefix)
    suffix = prefixed.removeprefix(prefix)
    ns_tag = f"{namespace}:"
    if suffix.startswith(ns_tag):
        if not suffix.removeprefix(ns_tag):
            raise ValueError(f"Redis 键名 {raw_key!r} 缺少命名空间 {ns_tag!r} 之后的业务后缀。")
        return prefixed
    return f"{prefix}{ns_tag}{suffix}"


def _decode_redis_text(raw: Any) -> str:
    """兼容 `decode_responses=True/False` 两类 Redis 客户端返回的字符串或字节串。"""
    if isinstance(raw, bytes):
        return raw.decode("utf-8")
    if isinstance(raw, (bytearray, memoryview)):
        return bytes(raw).decode("utf-8")
    return str(raw)


def _encode_idempotency(key: str, status: IdempotencyStatus, payload: Any) -> str:
    return json.dumps(
        {"key": key, "status": status, "payload": payload},
        ensure_ascii=False,
    )


def _decode_idempotency(storage_key: str, raw: Any) -> IdempotencyRecord:
    parsed = json.loads(_decode_redis_text(raw))
    status = parsed.get("status")
    if status not in ("in_progress", "completed"):
        raise ValueError(f"幂等记录状态非法：{status!r}")
    return IdempotencyRecord(
        key=str(parsed.get("key") or storage_key),
        status=status,
        payload=parsed.get("payload"),
    )


def _parse_lua_rate_limit_result(raw_result: Any, *, limit: int) -> RateLimitResult:
    allowed_flag = int(raw_result[0])
    remaining = max(0, int(raw_result[1]))
    retry_ms = int(raw_result[2])
    if allowed_flag == 1:
        return RateLimitResult(
            allowed=True,
            limit=limit,
            remaining=remaining,
            retry_after_seconds=0.0,
        )
    return RateLimitResult(
        allowed=False,
        limit=limit,
        remaining=0,
        retry_after_seconds=round(max(1, retry_ms) / 1000.0, 3),
    )


def _wrap_redis_error(
    resource_label: str,
    uri: str,
    exc: Exception,
    cfg: Settings,
) -> StorageConnectionError:
    """将外部 Redis 建连、超时或鉴权异常经全链路脱敏后包装为统一 Fail-Fast 异常。"""
    sanitized_uri = redact_text(uri, settings=cfg)
    sanitized_detail = redact_text(str(exc), settings=cfg).strip()
    return StorageConnectionError(
        f"外部 Redis {resource_label}初始化失败（目标：{sanitized_uri}；"
        f"Fail-Fast，拒绝静默回退进程内内存）：{sanitized_detail}。"
        "如需临时离线本地运行，请设置 STORAGE_BACKEND_MODE=local。"
    )


# region cache-factory-memory
class InMemoryCacheBackend:
    """进程内线程安全内存缓存、滑动窗口限流与幂等锁实现（零 Docker 本地对等回退）。"""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        key_prefix: str | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._key_prefix = _resolve_validated_prefix(settings=settings, prefix=key_prefix)
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._kv: dict[str, tuple[str, float | None]] = {}
        self._rate_windows: dict[str, tuple[deque[float], float]] = {}

    @property
    def backend_name(self) -> CacheBackendKind:
        return "memory"

    def _resolve_key(self, key: str) -> str:
        return resolve_redis_key(key, prefix=self._key_prefix)

    def _get_raw_unlocked(self, storage_key: str) -> str | None:
        entry = self._kv.get(storage_key)
        if entry is None:
            return None
        raw_value, expires_at = entry
        if expires_at is not None and self._clock() >= expires_at:
            self._kv.pop(storage_key, None)
            return None
        return raw_value

    def ping(self) -> bool:
        return True

    def get_json(self, key: str) -> Any | None:
        storage_key = self._resolve_key(key)
        with self._lock:
            raw = self._get_raw_unlocked(storage_key)
        return None if raw is None else json.loads(raw)

    def set_json(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float | None = None,
    ) -> None:
        _validate_positive_ttl(ttl_seconds, allow_none=True)
        storage_key = self._resolve_key(key)
        encoded = json.dumps(value, ensure_ascii=False)
        with self._lock:
            expires_at = None if ttl_seconds is None else self._clock() + float(ttl_seconds)
            self._kv[storage_key] = (encoded, expires_at)

    def delete(self, key: str) -> bool:
        storage_key = self._resolve_key(key)
        with self._lock:
            now = self._clock()
            existed_kv = False
            kv_entry = self._kv.pop(storage_key, None)
            if kv_entry is not None:
                _, kv_expires_at = kv_entry
                existed_kv = kv_expires_at is None or now < kv_expires_at

            existed_rl = False
            rl_entry = self._rate_windows.pop(storage_key, None)
            if rl_entry is not None:
                _, rl_expires_at = rl_entry
                existed_rl = now < rl_expires_at

            return existed_kv or existed_rl

    def check_rate_limit(
        self,
        bucket: str,
        *,
        limit: int,
        window_seconds: float,
    ) -> RateLimitResult:
        _validate_rate_limit_args(limit, window_seconds)
        storage_key = _resolve_namespaced_key("ratelimit", bucket, prefix=self._key_prefix)
        with self._lock:
            now = self._clock()
            window_start = now - float(window_seconds)
            entry = self._rate_windows.get(storage_key)
            if entry is None or now >= entry[1]:
                dq: deque[float] = deque()
            else:
                dq = entry[0]
            while dq and dq[0] <= window_start:
                dq.popleft()

            expires_at = now + float(window_seconds)
            if len(dq) < limit:
                dq.append(now)
                self._rate_windows[storage_key] = (dq, expires_at)
                return RateLimitResult(
                    allowed=True,
                    limit=limit,
                    remaining=limit - len(dq),
                    retry_after_seconds=0.0,
                )

            self._rate_windows[storage_key] = (dq, expires_at)
            retry_after = max(0.001, round((dq[0] + float(window_seconds)) - now, 3))
            return RateLimitResult(
                allowed=False,
                limit=limit,
                remaining=0,
                retry_after_seconds=retry_after,
            )

    def acquire_idempotency(
        self,
        key: str,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_LOCK_TTL_SECONDS,
    ) -> bool:
        _validate_positive_ttl(ttl_seconds, allow_none=False)
        storage_key = _resolve_namespaced_key("idempotency", key, prefix=self._key_prefix)
        encoded = _encode_idempotency(storage_key, "in_progress", None)
        with self._lock:
            if self._get_raw_unlocked(storage_key) is not None:
                return False
            self._kv[storage_key] = (encoded, self._clock() + float(ttl_seconds))
            return True

    def complete_idempotency(
        self,
        key: str,
        payload: Any,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_RESULT_TTL_SECONDS,
    ) -> IdempotencyRecord:
        _validate_positive_ttl(ttl_seconds, allow_none=False)
        storage_key = _resolve_namespaced_key("idempotency", key, prefix=self._key_prefix)
        encoded = _encode_idempotency(storage_key, "completed", payload)
        with self._lock:
            self._kv[storage_key] = (encoded, self._clock() + float(ttl_seconds))
        return _decode_idempotency(storage_key, encoded)

    def get_idempotency(self, key: str) -> IdempotencyRecord | None:
        storage_key = _resolve_namespaced_key("idempotency", key, prefix=self._key_prefix)
        with self._lock:
            raw = self._get_raw_unlocked(storage_key)
        return None if raw is None else _decode_idempotency(storage_key, raw)

    def close(self) -> None:
        """进程内实现无需释放外部连接，保持与 Redis 后端对称的关闭接口。"""


class _AsyncInMemoryCacheBackend:
    """将进程内 `InMemoryCacheBackend` 包装为 `AsyncCacheBackend` 协议。"""

    def __init__(self, inner: InMemoryCacheBackend) -> None:
        self._inner = inner

    @property
    def backend_name(self) -> CacheBackendKind:
        return self._inner.backend_name

    async def ping(self) -> bool:
        return self._inner.ping()

    async def get_json(self, key: str) -> Any | None:
        return self._inner.get_json(key)

    async def set_json(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float | None = None,
    ) -> None:
        self._inner.set_json(key, value, ttl_seconds=ttl_seconds)

    async def delete(self, key: str) -> bool:
        return self._inner.delete(key)

    async def check_rate_limit(
        self,
        bucket: str,
        *,
        limit: int,
        window_seconds: float,
    ) -> RateLimitResult:
        return self._inner.check_rate_limit(
            bucket,
            limit=limit,
            window_seconds=window_seconds,
        )

    async def acquire_idempotency(
        self,
        key: str,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_LOCK_TTL_SECONDS,
    ) -> bool:
        return self._inner.acquire_idempotency(key, ttl_seconds=ttl_seconds)

    async def complete_idempotency(
        self,
        key: str,
        payload: Any,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_RESULT_TTL_SECONDS,
    ) -> IdempotencyRecord:
        return self._inner.complete_idempotency(key, payload, ttl_seconds=ttl_seconds)

    async def get_idempotency(self, key: str) -> IdempotencyRecord | None:
        return self._inner.get_idempotency(key)

    async def aclose(self) -> None:
        self._inner.close()


# endregion cache-factory-memory


# region cache-factory-redis
class RedisCacheBackend:
    """基于 Redis 8 同步客户端的缓存、原子 Lua 滑动窗口限流与幂等锁实现。"""

    def __init__(
        self,
        client: redis_sync.Redis,
        *,
        settings: Settings | None = None,
        key_prefix: str | None = None,
    ) -> None:
        self._client = client
        self._key_prefix = _resolve_validated_prefix(settings=settings, prefix=key_prefix)

    @property
    def backend_name(self) -> CacheBackendKind:
        return "redis"

    def _resolve_key(self, key: str) -> str:
        return resolve_redis_key(key, prefix=self._key_prefix)

    def ping(self) -> bool:
        return bool(self._client.ping())

    def get_json(self, key: str) -> Any | None:
        storage_key = self._resolve_key(key)
        raw = self._client.get(storage_key)
        if raw is None:
            return None
        return json.loads(_decode_redis_text(raw))

    def set_json(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float | None = None,
    ) -> None:
        _validate_positive_ttl(ttl_seconds, allow_none=True)
        storage_key = self._resolve_key(key)
        encoded = json.dumps(value, ensure_ascii=False)
        if ttl_seconds is None:
            self._client.set(storage_key, encoded)
        else:
            self._client.set(storage_key, encoded, px=_to_ttl_ms(ttl_seconds))

    def delete(self, key: str) -> bool:
        storage_key = self._resolve_key(key)
        return int(self._client.delete(storage_key)) > 0

    def check_rate_limit(
        self,
        bucket: str,
        *,
        limit: int,
        window_seconds: float,
    ) -> RateLimitResult:
        _validate_rate_limit_args(limit, window_seconds)
        storage_key = _resolve_namespaced_key("ratelimit", bucket, prefix=self._key_prefix)
        member = uuid.uuid4().hex
        raw_res = self._client.eval(
            _SLIDING_WINDOW_LUA,
            1,
            storage_key,
            limit,
            _to_ttl_ms(window_seconds),
            member,
        )
        return _parse_lua_rate_limit_result(raw_res, limit=limit)

    def acquire_idempotency(
        self,
        key: str,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_LOCK_TTL_SECONDS,
    ) -> bool:
        _validate_positive_ttl(ttl_seconds, allow_none=False)
        storage_key = _resolve_namespaced_key("idempotency", key, prefix=self._key_prefix)
        encoded = _encode_idempotency(storage_key, "in_progress", None)
        acquired = self._client.set(
            storage_key,
            encoded,
            nx=True,
            px=_to_ttl_ms(ttl_seconds),
        )
        return bool(acquired)

    def complete_idempotency(
        self,
        key: str,
        payload: Any,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_RESULT_TTL_SECONDS,
    ) -> IdempotencyRecord:
        _validate_positive_ttl(ttl_seconds, allow_none=False)
        storage_key = _resolve_namespaced_key("idempotency", key, prefix=self._key_prefix)
        encoded = _encode_idempotency(storage_key, "completed", payload)
        self._client.set(storage_key, encoded, px=_to_ttl_ms(ttl_seconds))
        return _decode_idempotency(storage_key, encoded)

    def get_idempotency(self, key: str) -> IdempotencyRecord | None:
        storage_key = _resolve_namespaced_key("idempotency", key, prefix=self._key_prefix)
        raw = self._client.get(storage_key)
        if raw is None:
            return None
        return _decode_idempotency(storage_key, raw)

    def close(self) -> None:
        self._client.close()


class AsyncRedisCacheBackend:
    """基于 Redis 8 异步客户端的缓存、原子 Lua 滑动窗口限流与幂等锁实现。"""

    def __init__(
        self,
        client: redis_async.Redis,
        *,
        settings: Settings | None = None,
        key_prefix: str | None = None,
    ) -> None:
        self._client = client
        self._key_prefix = _resolve_validated_prefix(settings=settings, prefix=key_prefix)

    @property
    def backend_name(self) -> CacheBackendKind:
        return "redis"

    def _resolve_key(self, key: str) -> str:
        return resolve_redis_key(key, prefix=self._key_prefix)

    async def ping(self) -> bool:
        return bool(await self._client.ping())

    async def get_json(self, key: str) -> Any | None:
        storage_key = self._resolve_key(key)
        raw = await self._client.get(storage_key)
        if raw is None:
            return None
        return json.loads(_decode_redis_text(raw))

    async def set_json(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float | None = None,
    ) -> None:
        _validate_positive_ttl(ttl_seconds, allow_none=True)
        storage_key = self._resolve_key(key)
        encoded = json.dumps(value, ensure_ascii=False)
        if ttl_seconds is None:
            await self._client.set(storage_key, encoded)
        else:
            await self._client.set(storage_key, encoded, px=_to_ttl_ms(ttl_seconds))

    async def delete(self, key: str) -> bool:
        storage_key = self._resolve_key(key)
        return int(await self._client.delete(storage_key)) > 0

    async def check_rate_limit(
        self,
        bucket: str,
        *,
        limit: int,
        window_seconds: float,
    ) -> RateLimitResult:
        _validate_rate_limit_args(limit, window_seconds)
        storage_key = _resolve_namespaced_key("ratelimit", bucket, prefix=self._key_prefix)
        member = uuid.uuid4().hex
        raw_res = await self._client.eval(
            _SLIDING_WINDOW_LUA,
            1,
            storage_key,
            limit,
            _to_ttl_ms(window_seconds),
            member,
        )
        return _parse_lua_rate_limit_result(raw_res, limit=limit)

    async def acquire_idempotency(
        self,
        key: str,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_LOCK_TTL_SECONDS,
    ) -> bool:
        _validate_positive_ttl(ttl_seconds, allow_none=False)
        storage_key = _resolve_namespaced_key("idempotency", key, prefix=self._key_prefix)
        encoded = _encode_idempotency(storage_key, "in_progress", None)
        acquired = await self._client.set(
            storage_key,
            encoded,
            nx=True,
            px=_to_ttl_ms(ttl_seconds),
        )
        return bool(acquired)

    async def complete_idempotency(
        self,
        key: str,
        payload: Any,
        *,
        ttl_seconds: float = DEFAULT_IDEMPOTENCY_RESULT_TTL_SECONDS,
    ) -> IdempotencyRecord:
        _validate_positive_ttl(ttl_seconds, allow_none=False)
        storage_key = _resolve_namespaced_key("idempotency", key, prefix=self._key_prefix)
        encoded = _encode_idempotency(storage_key, "completed", payload)
        await self._client.set(storage_key, encoded, px=_to_ttl_ms(ttl_seconds))
        return _decode_idempotency(storage_key, encoded)

    async def get_idempotency(self, key: str) -> IdempotencyRecord | None:
        storage_key = _resolve_namespaced_key("idempotency", key, prefix=self._key_prefix)
        raw = await self._client.get(storage_key)
        if raw is None:
            return None
        return _decode_idempotency(storage_key, raw)

    async def aclose(self) -> None:
        await self._client.aclose()


@contextmanager
def open_cache_backend(
    *,
    settings: Settings | None = None,
    key_prefix: str | None = None,
    socket_timeout_seconds: float = DEFAULT_REDIS_TIMEOUT_SECONDS,
) -> Iterator[CacheBackend]:
    """同步上下文管理式双模缓存与限流工厂。

    Args:
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。
        key_prefix: 可选自定义键前缀；缺省时沿用 `REDIS_KEY_PREFIX`。
        socket_timeout_seconds: 外部 Redis 建连与读写超时秒数。

    Yields:
        满足 `CacheBackend` 协议的 `InMemoryCacheBackend` 或已完成 `PING` 探活的
        `RedisCacheBackend`。
    """
    cfg = settings or get_settings()
    resolved_prefix = _resolve_validated_prefix(settings=cfg, prefix=key_prefix)
    kind = resolve_cache_backend(cfg)

    if kind == "memory":
        backend: CacheBackend = InMemoryCacheBackend(settings=cfg, key_prefix=resolved_prefix)
        try:
            yield backend
        finally:
            backend.close()
        return

    assert cfg.redis_url is not None
    uri = cfg.redis_url.get_secret_value().strip()
    client: redis_sync.Redis | None = None
    try:
        client = redis_sync.Redis.from_url(
            uri,
            decode_responses=True,
            socket_connect_timeout=socket_timeout_seconds,
            socket_timeout=socket_timeout_seconds,
        )
        client.ping()
    except Exception as exc:
        if client is not None:
            with suppress(Exception):
                client.close()
        # 使用 from None 切断未脱敏原始异常链，防止 traceback 暴露明文密码或外部主机
        raise _wrap_redis_error("缓存限流工厂", uri, exc, cfg) from None

    backend = RedisCacheBackend(client, settings=cfg, key_prefix=resolved_prefix)
    try:
        yield backend
    finally:
        backend.close()


@asynccontextmanager
async def open_async_cache_backend(
    *,
    settings: Settings | None = None,
    key_prefix: str | None = None,
    socket_timeout_seconds: float = DEFAULT_REDIS_TIMEOUT_SECONDS,
) -> AsyncIterator[AsyncCacheBackend]:
    """异步上下文管理式双模缓存与限流工厂。

    Args:
        settings: 可选只读环境配置快照；缺省时读取当前环境配置。
        key_prefix: 可选自定义键前缀；缺省时沿用 `REDIS_KEY_PREFIX`。
        socket_timeout_seconds: 外部 Redis 建连与读写超时秒数。

    Yields:
        满足 `AsyncCacheBackend` 协议的异步内存包装或已完成 `PING` 探活的
        `AsyncRedisCacheBackend`。
    """
    cfg = settings or get_settings()
    resolved_prefix = _resolve_validated_prefix(settings=cfg, prefix=key_prefix)
    kind = resolve_cache_backend(cfg)

    if kind == "memory":
        backend: AsyncCacheBackend = _AsyncInMemoryCacheBackend(
            InMemoryCacheBackend(settings=cfg, key_prefix=resolved_prefix)
        )
        try:
            yield backend
        finally:
            await backend.aclose()
        return

    assert cfg.redis_url is not None
    uri = cfg.redis_url.get_secret_value().strip()
    client: redis_async.Redis | None = None
    try:
        client = redis_async.Redis.from_url(
            uri,
            decode_responses=True,
            socket_connect_timeout=socket_timeout_seconds,
            socket_timeout=socket_timeout_seconds,
        )
        await client.ping()
    except Exception as exc:
        if client is not None:
            with suppress(Exception):
                await client.aclose()
        # 使用 from None 切断未脱敏原始异常链，防止 traceback 暴露明文密码或外部主机
        raise _wrap_redis_error("异步缓存限流工厂", uri, exc, cfg) from None

    backend = AsyncRedisCacheBackend(client, settings=cfg, key_prefix=resolved_prefix)
    try:
        yield backend
    finally:
        await backend.aclose()


# endregion cache-factory-redis
