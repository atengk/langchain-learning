"""Lab 16 生产级 FastAPI 原生 SSE 流式网关与 Redis 8 弹性护栏。

核心特性：
- 零第三方 SSE 扩展：直接使用 FastAPI 0.168+ 原生 `fastapi.sse.EventSourceResponse` 与
  `ServerSentEvent` 桥接 LangGraph 多模式异步流（`messages` / `updates` / `custom`）；
- 双模 Redis 8 弹性底座：通过公共 `open_async_cache_backend` 实现规范化响应缓存（`X-Cache`）、
  租户滑动窗口限流（`429` + `Retry-After` + `X-RateLimit-*`）与 `Idempotency-Key` 幂等防重；
- 生产边界安全加固：租户 `X-API-Key` 鉴权（`401`）、输入字数上限校验（`422`）、单次推理超时熔断、
  全局异常 `redact_text` 脱敏、纯 ASGI 无缓冲 `X-Request-ID` 贯穿以及 `/healthz` / `/readyz` 探针。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langgraph.checkpoint.base import BaseCheckpointSaver
from starlette.exceptions import HTTPException as StarletteHTTPException

from lab_16_serving_and_resilience.graph import build_serving_graph
from lab_16_serving_and_resilience.schemas import (
    DEFAULT_DEMO_TENANT_KEYS,
    DEFAULT_MAX_QUERY_CHARS,
    AgentInvokeRequest,
    AgentInvokeResponse,
    GatewayErrorResponse,
    HealthResponse,
    ModelTier,
    ReadinessResponse,
)
from langchain_learning import (
    AsyncCacheBackend,
    ObservabilitySession,
    Settings,
    get_settings,
    open_async_cache_backend,
    open_async_checkpointer,
    open_observability,
    redact_text,
)


@dataclass
class _GatewayRuntime:
    """FastAPI 生命周期内托管的共享运行时资源。"""

    settings: Settings
    cache_backend: AsyncCacheBackend
    graph: Any
    obs_session: ObservabilitySession | None


@dataclass(frozen=True)
class _StreamCacheContext:
    """SSE 路由前置缓存预查上下文，避免裸元组在依赖与路由间传递。"""

    tenant_id: str
    cache_key: str
    cached_payload: dict[str, Any] | None


class _RequestIDMiddleware:
    """纯 ASGI 中间件：向全部响应（含错误与原生 SSE 流）无缓冲贯穿 X-Request-ID。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming_id = ""
        for raw_key, raw_val in scope.get("headers", ()):
            if raw_key.lower() == b"x-request-id":
                incoming_id = raw_val.decode("latin-1").strip()
                break

        # 仅保留安全单行可打印字符，防止响应头注入
        safe_id = "".join(ch for ch in incoming_id if 33 <= ord(ch) <= 126)[:64]
        request_id = safe_id or f"req-{uuid.uuid4().hex[:12]}"
        scope.setdefault("state", {})["request_id"] = request_id

        async def _send_with_request_id(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers: list[tuple[bytes, bytes]] = list(message.get("headers", ()))
                if not any(k.lower() == b"x-request-id" for k, _ in headers):
                    headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, _send_with_request_id)


def _get_request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", None) or f"req-{uuid.uuid4().hex[:12]}")


def build_normalized_cache_key(tenant_id: str, service: str, query: str) -> str:
    """对租户、服务名与空白归一化后的问题生成确定性缓存键。"""
    normalized_service = service.strip().lower()
    normalized_query = " ".join(query.split()).lower()
    raw = f"{tenant_id}|{normalized_service}|{normalized_query}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"lab16:cache:{digest}"


def _build_idempotency_key(tenant_id: str, raw_header: str) -> str:
    """按租户隔离并哈希化 Idempotency-Key，防止特殊字符越过 Redis 键字符白名单。"""
    digest = hashlib.sha256(raw_header.strip().encode("utf-8")).hexdigest()[:24]
    return f"lab16:idem:{tenant_id}:{digest}"


def _build_graph_input(body: AgentInvokeRequest, tenant_id: str) -> dict[str, Any]:
    """统一构造同步与流式入口共用的图初始状态。"""
    return {
        "messages": [HumanMessage(content=body.query)],
        "service_name": body.service.strip(),
        "tenant_id": tenant_id,
        "stage": "init",
        "tool_rounds": 0,
    }


async def _release_idempotency_lock(
    cache_backend: AsyncCacheBackend,
    idem_storage_key: str | None,
) -> None:
    """在推理超时或落盘失败时主动释放幂等 in_progress 占位锁，避免重试长期卡在 409。"""
    if idem_storage_key is None:
        return
    with suppress(Exception):
        await cache_backend.delete(f"idempotency:{idem_storage_key}")


def _is_valid_cached_payload(cached: Any) -> bool:
    """仅当缓存中存在非空排障结论时判定为有效命中，避免缓存空答复。"""
    return isinstance(cached, dict) and bool(str(cached.get("answer") or "").strip())


def _extract_answer_and_tools(messages: list[BaseMessage]) -> tuple[str, list[str]]:
    """仅从本轮最新用户消息之后提取最终答复文本与工具名，防止复用 thread_id 串入历史工具。"""
    last_human_idx = -1
    for idx, msg in enumerate(messages):
        if isinstance(msg, HumanMessage):
            last_human_idx = idx
    turn_messages = messages[last_human_idx + 1 :] if last_human_idx >= 0 else messages

    tools_called: list[str] = []
    answer = ""
    for msg in turn_messages:
        if isinstance(msg, ToolMessage) and msg.name and msg.name not in tools_called:
            tools_called.append(msg.name)
        elif isinstance(msg, AIMessage) and isinstance(msg.content, str) and msg.content.strip():
            answer = msg.content.strip()
    return answer, tools_called


def _build_run_config(
    runtime: _GatewayRuntime,
    *,
    thread_id: str,
    tenant_id: str,
    request_id: str,
) -> dict[str, Any]:
    """统一组装绑定检查点线程与观测上下文的 RunnableConfig。"""
    metadata = {"tenant_id": tenant_id, "request_id": request_id, "lab": "lab-16"}
    if runtime.obs_session is not None:
        return runtime.obs_session.build_langchain_config(
            thread_id=thread_id,
            run_name="lab16_serving_gateway",
            metadata=metadata,
            tags=["lab-16", f"tenant:{tenant_id}"],
        )
    return {
        "configurable": {"thread_id": thread_id},
        "run_name": "lab16_serving_gateway",
        "metadata": metadata,
        "tags": ["lab-16", f"tenant:{tenant_id}"],
    }


# region lab16-app-factory
def create_agent_app(
    *,
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    cache_backend: AsyncCacheBackend | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    tenant_api_keys: Mapping[str, str] | None = None,
    require_auth: bool = True,
    rate_limit_requests: int = 10,
    rate_limit_window_seconds: float = 60.0,
    cache_ttl_seconds: float = 120.0,
    inference_timeout_seconds: float = 45.0,
    max_query_chars: int = DEFAULT_MAX_QUERY_CHARS,
    enable_observability: bool = True,
    settings: Settings | None = None,
) -> FastAPI:
    """构建带原生 SSE、Redis 8 弹性护栏与边界安全加固的 FastAPI Agent 微服务应用。"""
    cfg = settings or get_settings()
    resolved_keys = (
        dict(tenant_api_keys) if tenant_api_keys is not None else dict(DEFAULT_DEMO_TENANT_KEYS)
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            active_cache = (
                cache_backend
                if cache_backend is not None
                else await stack.enter_async_context(open_async_cache_backend(settings=cfg))
            )
            if checkpointer is not None:
                active_checkpointer = checkpointer
            elif model is not None:
                # 离线注入测试替身时默认使用内存 SQLite 检查点，避免在本地残留数据库文件
                active_checkpointer = await stack.enter_async_context(
                    open_async_checkpointer(settings=cfg, db_path=":memory:")
                )
            else:
                active_checkpointer = await stack.enter_async_context(
                    open_async_checkpointer(settings=cfg)
                )
            obs_session = (
                stack.enter_context(
                    open_observability(
                        settings=cfg,
                        service_name="lab-16-serving-gateway",
                    )
                )
                if enable_observability
                else None
            )
            graph = build_serving_graph(
                model=model,
                tier=tier,
                checkpointer=active_checkpointer,
                settings=cfg,
            )
            app.state.runtime = _GatewayRuntime(
                settings=cfg,
                cache_backend=active_cache,
                graph=graph,
                obs_session=obs_session,
            )
            yield

    app = FastAPI(
        title="Lab 16 · 云原生服务排障 Agent 流式网关",
        description=(
            "基于 FastAPI 原生 `fastapi.sse.EventSourceResponse`、LangGraph 多模式异步流式"
            "与公共 Redis 8 双模缓存/滑动窗口限流/幂等防重构建的生产级微服务示范。"
        ),
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(_RequestIDMiddleware)

    def _require_runtime(request: Request) -> _GatewayRuntime:
        runtime: _GatewayRuntime | None = getattr(request.app.state, "runtime", None)
        if runtime is None:
            raise RuntimeError("网关运行时尚未初始化，请确保已通过 ASGI lifespan 启动应用。")
        return runtime

    # endregion lab16-app-factory

    # region lab16-security-resilience
    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        """将 401/409/422/429/504 等 HTTP 异常统一封装为 GatewayErrorResponse 契约并脱敏。"""
        req_id = _get_request_id(request)
        headers = dict(exc.headers or {})
        headers.setdefault("X-Request-ID", req_id)
        safe_detail = (
            redact_text(str(exc.detail), settings=cfg).strip() or f"HTTP {exc.status_code}"
        )
        payload = GatewayErrorResponse(
            error=f"http_{exc.status_code}",
            detail=safe_detail,
            request_id=req_id,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=payload.model_dump(),
            headers=headers,
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """全局兜底异常脱敏：严禁向客户端暴露凭据、私有 IP 或内部堆栈。"""
        req_id = _get_request_id(request)
        safe_detail = redact_text(str(exc), settings=cfg).strip() or "内部推理服务异常"
        payload = GatewayErrorResponse(
            error="internal_server_error",
            detail=safe_detail,
            request_id=req_id,
        )
        return JSONResponse(
            status_code=500,
            content=payload.model_dump(),
            headers={"X-Request-ID": req_id},
        )

    async def _guard_tenant_request(
        request: Request,
        response: Response,
        body: AgentInvokeRequest,
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    ) -> str:
        """统一入口护栏依赖：按 鉴权(401) -> 长度上限(422) -> 滑动窗口限流(429) 顺序把关。"""
        if require_auth:
            if not x_api_key or x_api_key not in resolved_keys:
                raise HTTPException(
                    status_code=401,
                    detail="缺少或非法的 X-API-Key 租户凭据。",
                )
            tenant_id = resolved_keys[x_api_key]
        else:
            tenant_id = resolved_keys.get(x_api_key or "", "tenant-anonymous")

        if not body.query.strip():
            raise HTTPException(status_code=422, detail="query 不能为空白字符。")
        if len(body.query) > max_query_chars:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"query 长度超出上限（最大 {max_query_chars} 字符，"
                    f"当前 {len(body.query)} 字符）。"
                ),
            )

        runtime = _require_runtime(request)
        rl = await runtime.cache_backend.check_rate_limit(
            f"lab16:tenant:{tenant_id}",
            limit=rate_limit_requests,
            window_seconds=rate_limit_window_seconds,
        )
        response.headers["X-RateLimit-Limit"] = str(rl.limit)
        response.headers["X-RateLimit-Remaining"] = str(rl.remaining)
        if not rl.allowed:
            retry_after = str(max(1, math.ceil(rl.retry_after_seconds)))
            raise HTTPException(
                status_code=429,
                detail=(
                    f"租户 {tenant_id} 已触发滑动窗口限流"
                    f"（{rl.limit} req/{int(rate_limit_window_seconds)}s）。"
                ),
                headers={
                    "Retry-After": retry_after,
                    "X-RateLimit-Limit": str(rl.limit),
                    "X-RateLimit-Remaining": "0",
                },
            )
        return tenant_id

    # endregion lab16-security-resilience

    @app.get("/healthz", response_model=HealthResponse, tags=["Health"])
    async def healthz(request: Request) -> HealthResponse:
        """Kubernetes 存活探针（免鉴权、零外部依赖）。"""
        return HealthResponse(request_id=_get_request_id(request))

    @app.get(
        "/readyz",
        response_model=ReadinessResponse,
        responses={503: {"model": ReadinessResponse}},
        tags=["Health"],
    )
    async def readyz(request: Request) -> Response:
        """Kubernetes 就绪探针：实时探活缓存限流后端，不可用时返回脱敏 503。"""
        req_id = _get_request_id(request)
        runtime = _require_runtime(request)
        backend_name = runtime.cache_backend.backend_name
        try:
            ok = await runtime.cache_backend.ping()
        except Exception as exc:
            safe_msg = redact_text(str(exc), settings=cfg).strip()
            body = ReadinessResponse(
                status="not_ready",
                cache_backend=backend_name,
                request_id=req_id,
                detail=safe_msg,
            )
            return JSONResponse(status_code=503, content=body.model_dump())

        if not ok:
            body = ReadinessResponse(
                status="not_ready",
                cache_backend=backend_name,
                request_id=req_id,
                detail="缓存限流后端 PING 返回未就绪状态",
            )
            return JSONResponse(status_code=503, content=body.model_dump())

        body = ReadinessResponse(
            status="ready",
            cache_backend=backend_name,
            request_id=req_id,
        )
        return JSONResponse(status_code=200, content=body.model_dump())

    # region lab16-invoke-endpoint
    @app.post(
        "/v1/agent/invoke",
        response_model=AgentInvokeResponse,
        responses={
            401: {"model": GatewayErrorResponse},
            409: {"model": GatewayErrorResponse},
            429: {"model": GatewayErrorResponse},
        },
        tags=["Agent Gateway"],
    )
    async def invoke_agent(
        request: Request,
        response: Response,
        body: AgentInvokeRequest,
        tenant_id: str = Depends(_guard_tenant_request),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> AgentInvokeResponse:
        """同步排障 JSON 端点：串联 Idempotency-Key 幂等防重与规范化 TTL 缓存。"""
        started = time.perf_counter()
        req_id = _get_request_id(request)
        runtime = _require_runtime(request)
        thread_id = body.thread_id or f"thr-{uuid.uuid4().hex[:10]}"

        idem_storage_key: str | None = None
        if idempotency_key is not None and idempotency_key.strip():
            idem_storage_key = _build_idempotency_key(tenant_id, idempotency_key)
            acquired = await runtime.cache_backend.acquire_idempotency(
                idem_storage_key,
                ttl_seconds=max(60.0, inference_timeout_seconds * 2),
            )
            if not acquired:
                rec = await runtime.cache_backend.get_idempotency(idem_storage_key)
                if rec is not None and rec.status == "completed" and isinstance(rec.payload, dict):
                    replayed = {
                        **rec.payload,
                        "request_id": req_id,
                        "idempotent_replay": True,
                        "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                    }
                    response.headers["X-Idempotent-Replay"] = "true"
                    response.headers["X-Cache"] = "HIT" if replayed.get("cache_hit") else "MISS"
                    return AgentInvokeResponse.model_validate(replayed)
                raise HTTPException(
                    status_code=409,
                    detail="相同 Idempotency-Key 请求正在处理中，请稍后重试。",
                )

        cache_key = build_normalized_cache_key(tenant_id, body.service, body.query)
        try:
            if not body.bypass_cache:
                cached = await runtime.cache_backend.get_json(cache_key)
                if _is_valid_cached_payload(cached):
                    hit_payload = {
                        **cached,
                        "request_id": req_id,
                        "thread_id": thread_id,
                        "cache_hit": True,
                        "idempotent_replay": False,
                        "cache_backend": runtime.cache_backend.backend_name,
                        "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                    }
                    if idem_storage_key is not None:
                        await runtime.cache_backend.complete_idempotency(
                            idem_storage_key,
                            hit_payload,
                            ttl_seconds=300.0,
                        )
                    response.headers["X-Cache"] = "HIT"
                    response.headers["X-Idempotent-Replay"] = "false"
                    return AgentInvokeResponse.model_validate(hit_payload)

            graph_input = _build_graph_input(body, tenant_id)
            run_config = _build_run_config(
                runtime,
                thread_id=thread_id,
                tenant_id=tenant_id,
                request_id=req_id,
            )
            final_state = await asyncio.wait_for(
                runtime.graph.ainvoke(graph_input, config=run_config),
                timeout=inference_timeout_seconds,
            )
            answer, tools_called = _extract_answer_and_tools(final_state.get("messages", []))
            result = AgentInvokeResponse(
                request_id=req_id,
                thread_id=thread_id,
                tenant_id=tenant_id,
                service=body.service.strip(),
                answer=answer,
                tools_called=tools_called,
                cache_hit=False,
                idempotent_replay=False,
                cache_backend=runtime.cache_backend.backend_name,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            )
            serialized = result.model_dump()
            if answer:
                await runtime.cache_backend.set_json(
                    cache_key,
                    serialized,
                    ttl_seconds=cache_ttl_seconds,
                )
            if idem_storage_key is not None:
                await runtime.cache_backend.complete_idempotency(
                    idem_storage_key,
                    serialized,
                    ttl_seconds=300.0,
                )
        except TimeoutError:
            await _release_idempotency_lock(runtime.cache_backend, idem_storage_key)
            raise HTTPException(
                status_code=504,
                detail=f"单次推理超时（上限 {inference_timeout_seconds}s），已触发熔断。",
            ) from None
        except Exception:
            await _release_idempotency_lock(runtime.cache_backend, idem_storage_key)
            raise

        response.headers["X-Cache"] = "MISS"
        response.headers["X-Idempotent-Replay"] = "false"
        return result

    # endregion lab16-invoke-endpoint

    async def _resolve_stream_cache(
        request: Request,
        response: Response,
        body: AgentInvokeRequest,
        tenant_id: str = Depends(_guard_tenant_request),
    ) -> _StreamCacheContext:
        """在 SSE 响应头发出前完成规范化缓存预查并注入 X-Cache 响应头。"""
        runtime = _require_runtime(request)
        cache_key = build_normalized_cache_key(tenant_id, body.service, body.query)
        cached: Any = None
        if not body.bypass_cache:
            cached = await runtime.cache_backend.get_json(cache_key)
        hit_payload = cached if _is_valid_cached_payload(cached) else None
        response.headers["X-Cache"] = "HIT" if hit_payload is not None else "MISS"
        return _StreamCacheContext(
            tenant_id=tenant_id,
            cache_key=cache_key,
            cached_payload=hit_payload,
        )

    stream_cache_dep = Depends(_resolve_stream_cache)

    # region lab16-sse-endpoint
    @app.post(
        "/v1/agent/stream",
        response_class=EventSourceResponse,
        responses={
            401: {"model": GatewayErrorResponse},
            429: {"model": GatewayErrorResponse},
        },
        tags=["Agent Gateway"],
    )
    async def stream_agent(
        request: Request,
        body: AgentInvokeRequest,
        stream_ctx: _StreamCacheContext = stream_cache_dep,
    ) -> AsyncIterator[ServerSentEvent]:
        """FastAPI 原生 SSE 流式端点：将 LangGraph 多模式异步事件实时桥接为标准事件帧。"""
        started = time.perf_counter()
        req_id = _get_request_id(request)
        runtime = _require_runtime(request)
        tenant_id = stream_ctx.tenant_id
        cache_key = stream_ctx.cache_key
        cached = stream_ctx.cached_payload
        thread_id = body.thread_id or f"thr-{uuid.uuid4().hex[:10]}"
        is_hit = cached is not None
        seq = 0

        def _next_id() -> str:
            nonlocal seq
            seq += 1
            return f"{req_id}-{seq}"

        yield ServerSentEvent(
            event="meta",
            id=_next_id(),
            data={
                "request_id": req_id,
                "thread_id": thread_id,
                "tenant_id": tenant_id,
                "service": body.service.strip(),
                "cache_hit": is_hit,
                "cache_backend": runtime.cache_backend.backend_name,
            },
        )
        # 显式发送 SSE 保活注释帧（: keepalive），防止长推理期间反向代理静默断链
        yield ServerSentEvent(comment="keepalive")

        if cached is not None:
            yield ServerSentEvent(
                event="progress",
                id=_next_id(),
                data={"stage": "cache_hit", "percent": 100, "detail": "命中规范化响应缓存"},
            )
            yield ServerSentEvent(
                event="token",
                id=_next_id(),
                data={"delta": str(cached["answer"])},
            )
            yield ServerSentEvent(
                event="done",
                id=_next_id(),
                data={
                    "request_id": req_id,
                    "thread_id": thread_id,
                    "answer": str(cached["answer"]),
                    "tools_called": list(cached.get("tools_called", [])),
                    "cache_hit": True,
                    "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                },
            )
            return

        graph_input = _build_graph_input(body, tenant_id)
        run_config = _build_run_config(
            runtime,
            thread_id=thread_id,
            tenant_id=tenant_id,
            request_id=req_id,
        )

        answer_parts: list[str] = []
        tools_called: list[str] = []
        try:
            async with asyncio.timeout(inference_timeout_seconds):
                async for mode, chunk in runtime.graph.astream(
                    graph_input,
                    config=run_config,
                    stream_mode=["messages", "updates", "custom"],
                ):
                    if mode == "custom" and isinstance(chunk, dict):
                        yield ServerSentEvent(event="progress", id=_next_id(), data=chunk)
                    elif mode == "updates" and isinstance(chunk, dict):
                        tool_update = chunk.get("tools")
                        if isinstance(tool_update, dict):
                            for msg in tool_update.get("messages", []):
                                if (
                                    isinstance(msg, ToolMessage)
                                    and msg.name
                                    and msg.name not in tools_called
                                ):
                                    tools_called.append(msg.name)
                    elif mode == "messages":
                        msg, _meta = chunk
                        if (
                            isinstance(msg, (AIMessageChunk, AIMessage))
                            and isinstance(msg.content, str)
                            and msg.content
                        ):
                            answer_parts.append(msg.content)
                            yield ServerSentEvent(
                                event="token",
                                id=_next_id(),
                                data={"delta": msg.content},
                            )
        except TimeoutError:
            yield ServerSentEvent(
                event="error",
                id=_next_id(),
                data={
                    "code": "inference_timeout",
                    "message": f"流式推理超时（上限 {inference_timeout_seconds}s），已安全熔断。",
                    "request_id": req_id,
                },
            )
            return
        except Exception as exc:
            yield ServerSentEvent(
                event="error",
                id=_next_id(),
                data={
                    "code": "internal_error",
                    "message": redact_text(str(exc), settings=cfg).strip() or "流式推理异常",
                    "request_id": req_id,
                },
            )
            return

        full_answer = "".join(answer_parts).strip()
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if full_answer:
            # 缓存写入失败不阻断已成功流出的最终 done 帧
            with suppress(Exception):
                await runtime.cache_backend.set_json(
                    cache_key,
                    {
                        "request_id": req_id,
                        "thread_id": thread_id,
                        "tenant_id": tenant_id,
                        "service": body.service.strip(),
                        "answer": full_answer,
                        "tools_called": tools_called,
                        "cache_hit": False,
                        "idempotent_replay": False,
                        "cache_backend": runtime.cache_backend.backend_name,
                        "latency_ms": latency_ms,
                    },
                    ttl_seconds=cache_ttl_seconds,
                )
        yield ServerSentEvent(
            event="done",
            id=_next_id(),
            data={
                "request_id": req_id,
                "thread_id": thread_id,
                "answer": full_answer,
                "tools_called": tools_called,
                "cache_hit": False,
                "latency_ms": latency_ms,
            },
        )

    # endregion lab16-sse-endpoint

    return app
