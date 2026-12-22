"""OpsPilot FastAPI 原生两段式 SSE 服务化网关与生产弹性防线。

遵循 ADR-0005 与 Lab 16 生产服务化契约：
- 零第三方 SSE 扩展：基于 FastAPI 原生 `fastapi.sse.EventSourceResponse` 与 `ServerSentEvent`
  实现“首段 `/api/v1/incidents/stream` 命中中断即推送 `interrupt` 并优雅收束 +
  原线程 `/api/v1/incidents/{thread_id}/resume` 强校验续流 + `GET /api/v1/incidents/{thread_id}`
  页面刷新无损恢复”；
- 生产防线：`X-API-Key` 租户鉴权（401）、输入字数上限校验（422）、公共 `AsyncCacheBackend`
  滑动窗口限流（429 + `Retry-After` + `X-RateLimit-*`）、请求级 `Idempotency-Key` 并发防重
  （409 与 `X-Idempotent-Replay: true` 帧重放）、纯 ASGI 无缓冲 `X-Request-ID` 贯穿、
  `/healthz` 与脱敏 `/readyz` 探针以及全局异常 `redact_text` 脱敏；
- `GET /` 直接内嵌交付零前端构建的单文件亮/暗双模 Web 控制台。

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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from langchain_core.documents import BaseDocumentCompressor
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langgraph.types import Command
from pydantic import BaseModel, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from langchain_learning import (
    DeterministicEmbeddings,
    LocalLexicalReranker,
    Settings,
    get_settings,
    redact_text,
    resolve_cache_backend,
    resolve_milvus_backend,
    resolve_storage_backend,
)
from opspilot.console import render_opspilot_console_html
from opspilot.graph import (
    approval_decision_schema_for_action,
    build_opspilot_graph,
    postmortem_memory_namespace,
)
from opspilot.observability import build_opspilot_run_config
from opspilot.runtime import OpsPilotRuntime, open_opspilot_runtime
from opspilot.scenarios import (
    build_offline_scenario_models,
    list_scenario_catalog,
    resolve_scenario_for_service,
)
from opspilot.schemas import (
    ACTION_ALLOWED_PARAM_KEYS,
    ApprovalDecision,
    IncidentAlert,
    OpsPilotState,
    ServiceId,
    SeverityLevel,
)

DEFAULT_DEMO_TENANT_KEYS: dict[str, str] = {
    "opspilot-demo-key": "tenant-sre",
    "opspilot-audit-key": "tenant-audit",
}
DEFAULT_MAX_SUMMARY_CHARS = 600


class GatewayErrorResponse(BaseModel):
    """统一脱敏 HTTP 错误响应契约。"""

    error: str
    detail: str
    request_id: str


class HealthResponse(BaseModel):
    """Kubernetes 存活探针响应。"""

    status: Literal["ok"] = "ok"
    request_id: str


class ReadinessResponse(BaseModel):
    """Kubernetes 就绪探针响应。"""

    status: Literal["ready", "not_ready"]
    cache_backend: str
    storage_backend: str
    milvus_backend: str
    mcp_tool_count: int = Field(ge=0)
    request_id: str
    detail: str = ""


class IncidentStreamRequest(BaseModel):
    """发起应急两段式 SSE 排障请求载荷。"""

    incident_id: str | None = None
    service: ServiceId
    alert_summary: str
    severity: SeverityLevel = "P1"
    thread_id: str | None = None
    max_replan: int = Field(default=2, ge=0, le=5)


class IncidentResumeRequest(BaseModel):
    """原线程人工审批恢复请求载荷（进入流前按当前动作细粒度 Schema 强校验）。"""

    action: str
    reviewer: str
    reason: str = ""
    edited_params: dict[str, Any] | None = None


class IncidentThreadSnapshotResponse(BaseModel):
    """用于页面刷新恢复的线程检查点公开快照响应。"""

    request_id: str
    thread_id: str
    state: Literal["awaiting_approval", "resolved", "aborted", "escalated", "running"]
    alert: dict[str, Any] | None = None
    triage: dict[str, Any] | None = None
    telemetry: dict[str, Any] | None = None
    runbook: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None
    pending_interrupt: dict[str, Any] | None = None
    approval_decision: dict[str, Any] | None = None
    execution_receipt: dict[str, Any] | None = None
    postmortem: dict[str, Any] | None = None
    replan_count: int = Field(default=0, ge=0)
    max_replan: int = Field(default=2, ge=0)
    trace_log: list[str] = Field(default_factory=list)


@dataclass
class _OpsGatewayRuntime:
    """FastAPI 生命周期内托管的 OpsPilot 统一运行时与主图解析器。"""

    settings: Settings
    ops_runtime: OpsPilotRuntime
    shared_graph: Any | None
    offline_demo_mode: bool
    thread_graphs: dict[str, Any] = field(default_factory=dict)

    def resolve_graph(self, thread_id: str, alert: IncidentAlert | None = None) -> Any:
        """live/注入模型模式复用单例主图；offline 多剧本模式按线程绑定独立脚本模型集。"""
        if self.shared_graph is not None:
            return self.shared_graph
        if thread_id in self.thread_graphs:
            return self.thread_graphs[thread_id]
        if alert is not None and self.offline_demo_mode:
            scenario = resolve_scenario_for_service(alert.service)
            triage_m, tele_m, rb_m, plan_m = build_offline_scenario_models(
                scenario,
                alert,
                planner_rounds=4,
            )
            graph = build_opspilot_graph(
                runtime=self.ops_runtime,
                triage_model=triage_m,
                telemetry_model=tele_m,
                runbook_model=rb_m,
                planner_model=plan_m,
                enable_hitl=True,
            )
            self.thread_graphs[thread_id] = graph
            return graph
        # 兜底读取检查点快照（如仅查询历史线程）
        fallback_alert = IncidentAlert(
            incident_id="INC-FALLBACK",
            service="payment-gateway",
            alert_summary="检查点只读快照读取",
        )
        triage_m, tele_m, rb_m, plan_m = build_offline_scenario_models(
            "standard-rollback",
            fallback_alert,
            planner_rounds=2,
        )
        return build_opspilot_graph(
            runtime=self.ops_runtime,
            triage_model=triage_m,
            telemetry_model=tele_m,
            runbook_model=rb_m,
            planner_model=plan_m,
            enable_hitl=True,
        )


@dataclass(frozen=True)
class _StreamGuardContext:
    """SSE 发起端点前置护栏与幂等预检结果。"""

    tenant_id: str
    alert: IncidentAlert
    thread_id: str
    idem_storage_key: str | None
    replayed_events: list[dict[str, Any]] | None


@dataclass(frozen=True)
class _ResumeGuardContext:
    """SSE 审批续流端点前置护栏、强 Schema 校验与幂等预检结果。"""

    tenant_id: str
    thread_id: str
    decision_payload: dict[str, Any]
    idem_storage_key: str | None
    replayed_events: list[dict[str, Any]] | None


class _RequestIDMiddleware:
    """纯 ASGI 无缓冲中间件：向全部普通 JSON 与原生 SSE 响应贯穿安全 X-Request-ID。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = ""
        for raw_key, raw_val in scope.get("headers", ()):
            if raw_key.lower() == b"x-request-id":
                incoming = raw_val.decode("latin-1").strip()
                break

        safe_id = "".join(ch for ch in incoming if 33 <= ord(ch) <= 126)[:64]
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


def build_http_idempotency_key(tenant_id: str, scope: str, raw_header: str) -> str:
    """按租户与路由作用域哈希化请求级 Idempotency-Key，避免非法字符越界。"""
    digest = hashlib.sha256(raw_header.strip().encode("utf-8")).hexdigest()[:24]
    return f"opspilot:http_idem:{tenant_id}:{scope}:{digest}"


async def _release_http_idem_lock(runtime: OpsPilotRuntime, key: str | None) -> None:
    """异常或中断时按 idempotency: 子命名空间精准释放请求级并发防重锁。"""
    if key is None:
        return
    with suppress(Exception):
        await runtime.cache_backend.delete(f"idempotency:{key}")


def _redact_obj(value: Any, *, settings: Settings) -> Any:
    """递归对返回给前端或 SSE 的任意嵌套 JSON 字典/列表执行凭据与内网 IP 脱敏。"""
    if isinstance(value, str):
        return redact_text(value, settings=settings)
    if isinstance(value, list):
        return [_redact_obj(v, settings=settings) for v in value]
    if isinstance(value, dict):
        return {k: _redact_obj(v, settings=settings) for k, v in value.items()}
    return value


def _extract_interrupt_event(
    thread_id: str,
    snapshot: Any,
    *,
    settings: Settings,
) -> dict[str, Any] | None:
    """从检查点快照提取标准化中断载荷（含 thread_id、候选 plan 与可编辑键）。"""
    if not snapshot.interrupts:
        return None
    raw_val = snapshot.interrupts[0].value
    payload = dict(raw_val) if isinstance(raw_val, dict) else {"value": raw_val}
    plan_data = dict(snapshot.values.get("plan") or payload)
    result = {
        "thread_id": thread_id,
        "incident_id": plan_data.get("incident_id"),
        "plan": plan_data,
        "replan_count": int(payload.get("replan_count", snapshot.values.get("replan_count", 0))),
        "max_replan": int(payload.get("max_replan", snapshot.values.get("max_replan", 2))),
        "allowed_actions": list(payload.get("allowed_actions") or ["approve", "edit", "reject"]),
        "editable_param_keys": list(payload.get("editable_param_keys") or []),
    }
    return _redact_obj(result, settings=settings)


def _build_node_update_payload(
    node_name: str,
    update: Any,
    *,
    settings: Settings,
) -> dict[str, Any] | None:
    """仅抽取节点公开投影字段供 SSE `node_update` 展示，杜绝私有状态泄漏。"""
    if not isinstance(update, dict):
        return None
    payload: dict[str, Any] = {"node": node_name}
    for key in ("triage", "telemetry", "runbook", "plan", "status"):
        if key in update and update[key] is not None:
            payload[key] = _redact_obj(update[key], settings=settings)
    return payload if len(payload) > 1 else None


# region opspilot-gateway-factory
def create_opspilot_app(
    *,
    settings: Settings | None = None,
    offline: bool = False,
    embeddings: Embeddings | None = None,
    reranker: BaseDocumentCompressor | None = None,
    triage_model: BaseChatModel | None = None,
    telemetry_model: BaseChatModel | None = None,
    runbook_model: BaseChatModel | None = None,
    planner_model: BaseChatModel | None = None,
    data_dir: Path | None = None,
    telemetry_url: str | None = None,
    tenant_api_keys: Mapping[str, str] | None = None,
    require_auth: bool = True,
    rate_limit_requests: int = 30,
    rate_limit_window_seconds: float = 60.0,
    inference_timeout_seconds: float = 90.0,
    max_summary_chars: int = DEFAULT_MAX_SUMMARY_CHARS,
    enable_observability: bool = True,
    capture_spans_in_memory: bool = False,
    export_remote_spans: bool = True,
) -> FastAPI:
    """构建 OpsPilot 生产级 FastAPI 两段式 SSE 网关与内嵌双模 Web 控制台应用。"""
    base_cfg = settings or get_settings()
    if offline:
        offline_updates: dict[str, Any] = {
            "storage_backend_mode": "local",
            "langsmith_tracing": False,
        }
        if data_dir is None:
            offline_updates["storage_local_dir"] = base_cfg.storage_local_dir / "offline-gateway"
        cfg = base_cfg.model_copy(update=offline_updates)
    else:
        cfg = base_cfg

    resolved_keys = (
        dict(tenant_api_keys) if tenant_api_keys is not None else dict(DEFAULT_DEMO_TENANT_KEYS)
    )
    has_explicit_models = any(
        m is not None for m in (triage_model, telemetry_model, runbook_model, planner_model)
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active_embeddings = embeddings or (
            DeterministicEmbeddings(dimensions=64) if offline else None
        )
        active_reranker = reranker or (LocalLexicalReranker(top_n=3) if offline else None)
        ops_db = data_dir / "ops_state.sqlite" if data_dir is not None else None
        milvus_db = data_dir / "ops_milvus.db" if data_dir is not None else None
        ckpt_db = data_dir / "checkpoints.sqlite" if data_dir is not None else None
        store_db = data_dir / "store.sqlite" if data_dir is not None else None

        async with AsyncExitStack() as stack:
            ops_rt = await stack.enter_async_context(
                open_opspilot_runtime(
                    settings=cfg,
                    embeddings=active_embeddings,
                    reranker=active_reranker,
                    ops_db_path=ops_db,
                    milvus_db_path=milvus_db,
                    checkpoint_db_path=ckpt_db,
                    store_db_path=store_db,
                    telemetry_url=telemetry_url,
                    reset_ops_db=telemetry_url is None,
                    enable_observability=enable_observability,
                    observability_service_name="opspilot-gateway",
                    capture_spans_in_memory=capture_spans_in_memory,
                    export_remote_spans=export_remote_spans,
                )
            )
            # 预置历史成功复盘供标准剧本首次即演示跨线程回忆
            if ops_rt.store is not None:
                await ops_rt.store.aput(
                    postmortem_memory_namespace("payment-gateway"),
                    "PM-PAY-2026-01",
                    {
                        "incident_id": "PM-PAY-2026-01",
                        "service": "payment-gateway",
                        "text": (
                            "payment-gateway 发版引发 ERR_PG_POOL_EXHAUSTED 连接池耗尽，"
                            "首选 rollback_release 回滚稳定基线版本"
                        ),
                    },
                )

            shared_graph = (
                build_opspilot_graph(
                    runtime=ops_rt,
                    triage_model=triage_model,
                    telemetry_model=telemetry_model,
                    runbook_model=runbook_model,
                    planner_model=planner_model,
                    enable_hitl=True,
                )
                if (not offline or has_explicit_models)
                else None
            )
            app.state.gateway_runtime = _OpsGatewayRuntime(
                settings=cfg,
                ops_runtime=ops_rt,
                shared_graph=shared_graph,
                offline_demo_mode=offline and not has_explicit_models,
            )
            yield

    app = FastAPI(
        title="OpsPilot · 企业级研发故障应急与变更审批多智能体平台",
        description=(
            "基于 FastAPI 原生 EventSourceResponse 两段式 SSE、LangGraph 三态强校验中断、"
            "双重幂等执行与零构建双模 Web 控制台的企业级生产服务网关。"
        ),
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(_RequestIDMiddleware)

    def _require_gateway(request: Request) -> _OpsGatewayRuntime:
        gw: _OpsGatewayRuntime | None = getattr(request.app.state, "gateway_runtime", None)
        if gw is None:
            raise RuntimeError("OpsPilot 网关运行时尚未就绪，请通过 ASGI lifespan 启动应用。")
        return gw

    @app.exception_handler(StarletteHTTPException)
    async def _http_exc_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        req_id = _get_request_id(request)
        headers = dict(exc.headers or {})
        headers.setdefault("X-Request-ID", req_id)
        safe_detail = (
            redact_text(str(exc.detail), settings=cfg).strip() or f"HTTP {exc.status_code}"
        )
        body = GatewayErrorResponse(
            error=f"http_{exc.status_code}",
            detail=safe_detail,
            request_id=req_id,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=body.model_dump(),
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exc_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        req_id = _get_request_id(request)
        safe_detail = redact_text(str(exc.errors()), settings=cfg).strip() or "请求参数校验失败"
        body = GatewayErrorResponse(
            error="http_422",
            detail=safe_detail,
            request_id=req_id,
        )
        return JSONResponse(
            status_code=422,
            content=body.model_dump(),
            headers={"X-Request-ID": req_id},
        )

    @app.exception_handler(Exception)
    async def _unhandled_exc_handler(request: Request, exc: Exception) -> JSONResponse:
        req_id = _get_request_id(request)
        safe_detail = redact_text(str(exc), settings=cfg).strip() or "内部应急编排服务异常"
        body = GatewayErrorResponse(
            error="internal_server_error",
            detail=safe_detail,
            request_id=req_id,
        )
        return JSONResponse(
            status_code=500,
            content=body.model_dump(),
            headers={"X-Request-ID": req_id},
        )

    async def _guard_tenant_auth(
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    ) -> str:
        """入口第 1 关：X-API-Key 租户鉴权（401）。"""
        if require_auth:
            if not x_api_key or x_api_key not in resolved_keys:
                raise HTTPException(status_code=401, detail="缺少或非法的 X-API-Key 租户凭据。")
            return resolved_keys[x_api_key]
        return resolved_keys.get(x_api_key or "", "tenant-local")

    async def _enforce_rate_limit(
        request: Request,
        response: Response,
        tenant_id: str,
    ) -> None:
        """入口限流关：公共缓存驱动的租户滑动窗口限流（429 + Retry-After + X-RateLimit-*）。"""
        gw = _require_gateway(request)
        rl = await gw.ops_runtime.cache_backend.check_rate_limit(
            f"opspilot:tenant:{tenant_id}",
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

    async def _guard_tenant_auth_and_rate_limit(
        request: Request,
        response: Response,
        tenant_id: str = Depends(_guard_tenant_auth),
    ) -> str:
        """常规受保护端点组合护栏：鉴权（401）-> 滑动窗口限流（429）。"""
        await _enforce_rate_limit(request, response, tenant_id)
        return tenant_id

    # endregion opspilot-gateway-factory

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def web_console() -> HTMLResponse:
        """交付零前端构建的单文件亮/暗双模 Web 控制台。"""
        default_key = next(iter(resolved_keys), "")
        return HTMLResponse(
            content=render_opspilot_console_html(
                default_api_key=default_key,
                require_auth=require_auth,
                offline=offline,
            )
        )

    @app.get("/api/v1/scenarios", tags=["Console"])
    async def list_scenarios() -> dict[str, Any]:
        """返回 3 条内置核心故障演练剧本元数据，供 Web 控制台一键启动。"""
        return {"scenarios": list_scenario_catalog()}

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
    async def readyz(request: Request) -> JSONResponse:
        """Kubernetes 就绪探针：实时检测缓存限流后端与 MCP 工具就绪态，故障时返回脱敏 503。"""
        req_id = _get_request_id(request)
        gw = _require_gateway(request)
        ops_rt = gw.ops_runtime
        storage_desc = resolve_storage_backend(cfg)
        milvus_desc = resolve_milvus_backend(cfg)
        cache_desc = resolve_cache_backend(cfg)
        tool_count = len(ops_rt.mcp_tools)
        try:
            ok = await ops_rt.cache_backend.ping()
        except Exception as exc:
            safe_msg = redact_text(str(exc), settings=cfg).strip() or "缓存限流后端探活异常"
            body = ReadinessResponse(
                status="not_ready",
                cache_backend=cache_desc,
                storage_backend=storage_desc,
                milvus_backend=milvus_desc,
                mcp_tool_count=tool_count,
                request_id=req_id,
                detail=safe_msg,
            )
            return JSONResponse(status_code=503, content=body.model_dump())

        if not ok:
            body = ReadinessResponse(
                status="not_ready",
                cache_backend=cache_desc,
                storage_backend=storage_desc,
                milvus_backend=milvus_desc,
                mcp_tool_count=tool_count,
                request_id=req_id,
                detail="缓存限流后端 PING 返回未就绪",
            )
            return JSONResponse(status_code=503, content=body.model_dump())

        body = ReadinessResponse(
            status="ready",
            cache_backend=cache_desc,
            storage_backend=storage_desc,
            milvus_backend=milvus_desc,
            mcp_tool_count=tool_count,
            request_id=req_id,
        )
        return JSONResponse(status_code=200, content=body.model_dump())

    async def _check_http_idempotency(
        *,
        gw: _OpsGatewayRuntime,
        response: Response,
        tenant_id: str,
        scope: str,
        raw_header: str | None,
    ) -> tuple[str | None, list[dict[str, Any]] | None]:
        """在 SSE 响应头发送前完成请求级 Idempotency-Key 并发防重与重放检测。"""
        if raw_header is None or not raw_header.strip():
            return None, None
        idem_key = build_http_idempotency_key(tenant_id, scope, raw_header)
        acquired = await gw.ops_runtime.cache_backend.acquire_idempotency(
            idem_key,
            ttl_seconds=max(120.0, inference_timeout_seconds * 2),
        )
        if not acquired:
            rec = await gw.ops_runtime.cache_backend.get_idempotency(idem_key)
            if (
                rec is not None
                and rec.status == "completed"
                and isinstance(rec.payload, dict)
                and isinstance(rec.payload.get("events"), list)
            ):
                response.headers["X-Idempotent-Replay"] = "true"
                return idem_key, list(rec.payload["events"])
            raise HTTPException(
                status_code=409,
                detail="相同 Idempotency-Key 的应急请求正在处理中，已阻断并发重复下发。",
            )
        response.headers["X-Idempotent-Replay"] = "false"
        return idem_key, None

    async def _prepare_stream_guard(
        request: Request,
        response: Response,
        body: IncidentStreamRequest,
        tenant_id: str = Depends(_guard_tenant_auth),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> _StreamGuardContext:
        # 严格按 鉴权(401) -> 参数与长度校验(422) -> 限流(429) -> 幂等防重(409/重放) 顺序把关
        summary = body.alert_summary.strip()
        if len(summary) < 4:
            raise HTTPException(status_code=422, detail="alert_summary 至少需要 4 个非空白字符。")
        if len(summary) > max_summary_chars:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"alert_summary 长度超出上限（最大 {max_summary_chars} 字符，"
                    f"当前 {len(summary)} 字符）。"
                ),
            )
        incident_id = (body.incident_id or f"INC-WEB-{uuid.uuid4().hex[:6].upper()}").strip()
        thread_id = (body.thread_id or f"opspilot:{incident_id}").strip()
        try:
            alert = IncidentAlert(
                incident_id=incident_id,
                service=body.service,
                alert_summary=summary,
                severity=body.severity,
                tenant_id=tenant_id,
            )
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=redact_text(str(exc), settings=cfg),
            ) from None

        await _enforce_rate_limit(request, response, tenant_id)
        gw = _require_gateway(request)
        idem_key, replayed = await _check_http_idempotency(
            gw=gw,
            response=response,
            tenant_id=tenant_id,
            scope="stream",
            raw_header=idempotency_key,
        )
        return _StreamGuardContext(
            tenant_id=tenant_id,
            alert=alert,
            thread_id=thread_id,
            idem_storage_key=idem_key,
            replayed_events=replayed,
        )

    async def _prepare_resume_guard(
        thread_id: str,
        request: Request,
        response: Response,
        body: IncidentResumeRequest,
        tenant_id: str = Depends(_guard_tenant_auth),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> _ResumeGuardContext:
        if len(body.reason) > max_summary_chars:
            raise HTTPException(
                status_code=422,
                detail=f"reason 长度超出上限（最大 {max_summary_chars} 字符）。",
            )
        await _enforce_rate_limit(request, response, tenant_id)
        gw = _require_gateway(request)
        idem_key, replayed = await _check_http_idempotency(
            gw=gw,
            response=response,
            tenant_id=tenant_id,
            scope=f"resume:{thread_id}",
            raw_header=idempotency_key,
        )
        if replayed is not None:
            return _ResumeGuardContext(
                tenant_id=tenant_id,
                thread_id=thread_id,
                decision_payload={},
                idem_storage_key=idem_key,
                replayed_events=replayed,
            )

        try:
            graph = gw.resolve_graph(thread_id)
            snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
            if not snapshot.values:
                raise HTTPException(
                    status_code=404,
                    detail=f"未找到线程 {thread_id} 对应的检查点。",
                )
            if not snapshot.interrupts:
                raise HTTPException(
                    status_code=409,
                    detail=f"线程 {thread_id} 当前未处于审批中断态，无法重复提交恢复。",
                )

            # 离线多剧本进程重启恢复时，按检查点中记录的真实 alert 绑定对应微服务模型集
            if gw.offline_demo_mode and thread_id not in gw.thread_graphs:
                raw_alert = snapshot.values.get("alert")
                if isinstance(raw_alert, dict):
                    gw.resolve_graph(thread_id, IncidentAlert.model_validate(raw_alert))

            plan_dict = dict(snapshot.values.get("plan") or {})
            action_name = plan_dict.get("action")
            validator_cls = (
                approval_decision_schema_for_action(action_name)
                if action_name in ACTION_ALLOWED_PARAM_KEYS
                else ApprovalDecision
            )
            candidate: dict[str, Any] = {
                "action": body.action,
                "reviewer": body.reviewer,
                "reason": body.reason,
            }
            if body.edited_params is not None:
                candidate["edited_params"] = body.edited_params
            try:
                validated = validator_cls.model_validate(candidate)
            except ValidationError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=redact_text(str(exc), settings=cfg),
                ) from None
        except BaseException:
            await _release_http_idem_lock(gw.ops_runtime, idem_key)
            raise

        return _ResumeGuardContext(
            tenant_id=tenant_id,
            thread_id=thread_id,
            decision_payload=validated.model_dump(mode="json"),
            idem_storage_key=idem_key,
            replayed_events=None,
        )

    stream_guard_dep = Depends(_prepare_stream_guard)
    resume_guard_dep = Depends(_prepare_resume_guard)
    tenant_guard_dep = Depends(_guard_tenant_auth_and_rate_limit)

    # region opspilot-two-phase-sse
    async def _run_sse_segment(
        *,
        gw: _OpsGatewayRuntime,
        graph: Any,
        stream_input: Any,
        thread_id: str,
        tenant_id: str,
        request_id: str,
        phase: Literal["initial", "resume"],
        idem_storage_key: str | None,
        replayed_events: list[dict[str, Any]] | None,
    ) -> AsyncIterator[ServerSentEvent]:
        """两段式原生 SSE 核心桥接：流式转发节点事件，命中中断即优雅收束连接。"""
        started = time.perf_counter()
        seq = 0
        recorded: list[dict[str, Any]] = []

        def _make_event(ev_name: str, data: dict[str, Any]) -> ServerSentEvent:
            nonlocal seq
            seq += 1
            safe_data = _redact_obj(data, settings=cfg)
            recorded.append({"event": ev_name, "data": safe_data})
            return ServerSentEvent(event=ev_name, id=f"{request_id}-{seq}", data=safe_data)

        if replayed_events is not None:
            yield ServerSentEvent(comment="keepalive")
            for item in replayed_events:
                seq += 1
                yield ServerSentEvent(
                    event=str(item["event"]),
                    id=f"{request_id}-{seq}",
                    data=item["data"],
                )
            return

        yield _make_event(
            "meta",
            {
                "request_id": request_id,
                "thread_id": thread_id,
                "tenant_id": tenant_id,
                "phase": phase,
                "storage_backend": resolve_storage_backend(cfg),
                "cache_backend": resolve_cache_backend(cfg),
            },
        )
        yield ServerSentEvent(comment="keepalive")

        state_config = {"configurable": {"thread_id": thread_id}}
        run_config = build_opspilot_run_config(
            gw.ops_runtime,
            thread_id=thread_id,
            phase=phase,
            tenant_id=tenant_id,
            request_id=request_id,
        )
        try:
            async with asyncio.timeout(inference_timeout_seconds):
                async for mode, chunk in graph.astream(
                    stream_input,
                    config=run_config,
                    stream_mode=["messages", "updates", "custom"],
                ):
                    if mode == "custom" and isinstance(chunk, dict):
                        yield _make_event("progress", chunk)
                    elif mode == "updates" and isinstance(chunk, dict):
                        for node_name, update in chunk.items():
                            if node_name == "__interrupt__":
                                continue
                            pub = _build_node_update_payload(node_name, update, settings=cfg)
                            if pub is not None:
                                yield _make_event("node_update", pub)
                    elif mode == "messages":
                        msg, _meta = chunk
                        if (
                            isinstance(msg, (AIMessageChunk, AIMessage))
                            and isinstance(msg.content, str)
                            and msg.content.strip()
                            and not msg.content.lstrip().startswith("{")
                        ):
                            yield _make_event("token", {"delta": msg.content})

            snapshot = await graph.aget_state(state_config)
            interrupt_data = _extract_interrupt_event(thread_id, snapshot, settings=cfg)
            if interrupt_data is not None:
                yield _make_event("interrupt", interrupt_data)
            else:
                values = dict(snapshot.values)
                yield _make_event(
                    "done",
                    {
                        "request_id": request_id,
                        "thread_id": thread_id,
                        "status": values.get("status", "escalated"),
                        "plan": values.get("plan"),
                        "approval_decision": values.get("approval_decision"),
                        "execution_receipt": values.get("execution_receipt"),
                        "postmortem": values.get("postmortem"),
                        "replan_count": int(values.get("replan_count", 0)),
                        "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                    },
                )

            if idem_storage_key is not None:
                # 幂等记录回写失败不应在已发出的终结帧后再追加 error 帧破坏 SSE 契约
                with suppress(Exception):
                    await gw.ops_runtime.cache_backend.complete_idempotency(
                        idem_storage_key,
                        {"thread_id": thread_id, "events": recorded},
                        ttl_seconds=300.0,
                    )
        except TimeoutError:
            await _release_http_idem_lock(gw.ops_runtime, idem_storage_key)
            yield _make_event(
                "error",
                {
                    "code": "inference_timeout",
                    "message": (
                        f"应急编排流式超时（上限 {inference_timeout_seconds}s），已安全熔断。"
                    ),
                    "request_id": request_id,
                },
            )
        except BaseException as exc:
            await _release_http_idem_lock(gw.ops_runtime, idem_storage_key)
            if isinstance(exc, Exception):
                yield _make_event(
                    "error",
                    {
                        "code": "internal_error",
                        "message": redact_text(str(exc), settings=cfg).strip() or "流式处理异常",
                        "request_id": request_id,
                    },
                )
            else:
                raise
        finally:
            if gw.ops_runtime.observability is not None:
                with suppress(Exception):
                    gw.ops_runtime.observability.flush()

    @app.post(
        "/api/v1/incidents/stream",
        response_class=EventSourceResponse,
        responses={
            401: {"model": GatewayErrorResponse},
            409: {"model": GatewayErrorResponse},
            422: {"model": GatewayErrorResponse},
            429: {"model": GatewayErrorResponse},
        },
        tags=["OpsPilot SSE"],
    )
    async def stream_incident(
        request: Request,
        body: IncidentStreamRequest,
        guard: _StreamGuardContext = stream_guard_dep,
    ) -> AsyncIterator[ServerSentEvent]:
        """第一段 SSE：并行排查与应急规划，抵达审批门控后推送 interrupt 并优雅结束连接。"""
        gw = _require_gateway(request)
        graph = gw.resolve_graph(guard.thread_id, guard.alert)
        initial_state: OpsPilotState = {
            "incident_id": guard.alert.incident_id,
            "tenant_id": guard.tenant_id,
            "alert": guard.alert.model_dump(mode="json"),
            "plan_version": 0,
            "replan_count": 0,
            "max_replan": body.max_replan,
            "last_rejection_reason": "",
            "trace_log": [],
        }
        async for ev in _run_sse_segment(
            gw=gw,
            graph=graph,
            stream_input=initial_state,
            thread_id=guard.thread_id,
            tenant_id=guard.tenant_id,
            request_id=_get_request_id(request),
            phase="initial",
            idem_storage_key=guard.idem_storage_key,
            replayed_events=guard.replayed_events,
        ):
            yield ev

    @app.post(
        "/api/v1/incidents/{thread_id}/resume",
        response_class=EventSourceResponse,
        responses={
            401: {"model": GatewayErrorResponse},
            404: {"model": GatewayErrorResponse},
            409: {"model": GatewayErrorResponse},
            422: {"model": GatewayErrorResponse},
            429: {"model": GatewayErrorResponse},
        },
        tags=["OpsPilot SSE"],
    )
    async def resume_incident(
        request: Request,
        guard: _ResumeGuardContext = resume_guard_dep,
    ) -> AsyncIterator[ServerSentEvent]:
        """第二段 SSE：在原 thread_id 提交强校验三态审批决策，续流至再次中断或最终复盘完成。"""
        gw = _require_gateway(request)
        graph = gw.resolve_graph(guard.thread_id)
        async for ev in _run_sse_segment(
            gw=gw,
            graph=graph,
            stream_input=Command(resume=guard.decision_payload),
            thread_id=guard.thread_id,
            tenant_id=guard.tenant_id,
            request_id=_get_request_id(request),
            phase="resume",
            idem_storage_key=guard.idem_storage_key,
            replayed_events=guard.replayed_events,
        ):
            yield ev

    @app.get(
        "/api/v1/incidents/{thread_id}",
        response_model=IncidentThreadSnapshotResponse,
        responses={
            401: {"model": GatewayErrorResponse},
            404: {"model": GatewayErrorResponse},
            429: {"model": GatewayErrorResponse},
        },
        tags=["OpsPilot SSE"],
    )
    async def get_incident_snapshot(
        thread_id: str,
        request: Request,
        _tenant_id: str = tenant_guard_dep,
    ) -> IncidentThreadSnapshotResponse:
        """查询线程检查点公开快照，支持前端刷新无损恢复挂起的审批表单或终态复盘。"""
        gw = _require_gateway(request)
        graph = gw.resolve_graph(thread_id)
        snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        if not snapshot.values:
            raise HTTPException(status_code=404, detail=f"未找到线程 {thread_id} 对应的检查点。")

        values = dict(snapshot.values)
        pending = _extract_interrupt_event(thread_id, snapshot, settings=cfg)
        if pending is not None:
            state_label: Literal[
                "awaiting_approval", "resolved", "aborted", "escalated", "running"
            ] = "awaiting_approval"
        elif values.get("status") in ("resolved", "aborted", "escalated"):
            state_label = values["status"]
        else:
            state_label = "running"

        return IncidentThreadSnapshotResponse(
            request_id=_get_request_id(request),
            thread_id=thread_id,
            state=state_label,
            alert=_redact_obj(values.get("alert"), settings=cfg),
            triage=_redact_obj(values.get("triage"), settings=cfg),
            telemetry=_redact_obj(values.get("telemetry"), settings=cfg),
            runbook=_redact_obj(values.get("runbook"), settings=cfg),
            plan=_redact_obj(values.get("plan"), settings=cfg),
            pending_interrupt=pending,
            approval_decision=_redact_obj(values.get("approval_decision"), settings=cfg),
            execution_receipt=_redact_obj(values.get("execution_receipt"), settings=cfg),
            postmortem=_redact_obj(values.get("postmortem"), settings=cfg),
            replan_count=int(values.get("replan_count", 0)),
            max_replan=int(values.get("max_replan", 2)),
            trace_log=[
                redact_text(str(item), settings=cfg) for item in (values.get("trace_log") or [])
            ],
        )

    # endregion opspilot-two-phase-sse

    return app
