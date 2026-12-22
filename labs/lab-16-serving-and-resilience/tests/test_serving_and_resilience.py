"""Lab 16 服务化核心图、FastAPI 原生 SSE 网关与 Redis 8 弹性护栏测试。

默认 100% 离线确定性运行（通过 monkeypatch 隔离宿主机环境变量，以 ScriptedToolChatModel 与
内存缓存限流后端验证全部公开 HTTP/SSE 协议帧、缓存/限流/幂等/鉴权/超时脱敏与 langgraph.json）；
真实阿里云百炼流式 SSE 与条件外部 Redis 8 联动冒烟标记 @pytest.mark.live。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langgraph_cli.config import validate_config_file
from pydantic import Field

from lab_16_serving_and_resilience import (
    DEFAULT_DEMO_TENANT_KEYS,
    build_serving_graph,
    create_agent_app,
    make_langgraph_dev_graph,
    run_gateway_demo,
)
from lab_16_serving_and_resilience.cli import demo_main
from langchain_learning import (
    ScriptedToolChatModel,
    Settings,
    get_settings,
    open_async_cache_backend,
    resolve_cache_backend,
)

LAB_ROOT = Path(__file__).resolve().parents[1]

_ENV_VARS = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "LLM_BASE_URL",
    "LLM_FAST_MODEL",
    "LLM_SMART_MODEL",
    "REDIS_URL",
    "REDIS_KEY_PREFIX",
    "POSTGRES_URI",
    "STORAGE_BACKEND_MODE",
    "PHOENIX_COLLECTOR_ENDPOINT",
    "LANGFUSE_BASE_URL",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
)


@pytest.fixture(autouse=True)
def isolated_lab16_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """隔离宿主机模型、存储与观测环境变量（对 @pytest.mark.live 用例自动豁免）。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def _tool_call_msg(calls: list[tuple[str, dict[str, Any], str]]) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"name": name, "args": args, "id": cid, "type": "tool_call"}
            for name, args, cid in calls
        ],
    )


def test_langgraph_json_config_is_valid_offline() -> None:
    """离线校验 langgraph.json 合法性及导出图入口存在。"""
    config_path = LAB_ROOT / "langgraph.json"
    assert config_path.is_file()
    validated = validate_config_file(config_path)
    assert "ops_serving_agent" in validated["graphs"]
    assert validated["graphs"]["ops_serving_agent"].endswith(":make_langgraph_dev_graph")
    assert callable(make_langgraph_dev_graph)


async def test_build_serving_graph_emits_custom_updates_and_token_chunks() -> None:
    """验证云原生服务排障核心图在多模式 astream 下输出 progress、工具更新与增量 Token。"""
    scripted = ScriptedToolChatModel.from_messages(
        [
            _tool_call_msg(
                [
                    ("inspect_k8s_pod_health", {"service": "order-gateway"}, "t1"),
                    ("query_gateway_latency", {"service": "order-gateway"}, "t2"),
                ]
            ),
            AIMessage(
                content=(
                    "【根因定位】order-gateway 存在 2 次 OOMKilled 重启且上游连接池饱和，"
                    "导致 P99 延迟升至 940ms。\n"
                    "【应急止血】先扩容副本并调高内存限额至 1Gi，同时复核最新镜像内存占用。"
                )
            ),
        ],
        stream_chunk_size=14,
    )
    graph = build_serving_graph(model=scripted)

    custom_events: list[dict[str, Any]] = []
    update_nodes: list[str] = []
    token_chunks: list[str] = []

    async for mode, chunk in graph.astream(
        {
            "messages": [HumanMessage(content="请排查 order-gateway 延迟飙升原因")],
            "service_name": "order-gateway",
            "tenant_id": "tenant-alpha",
            "stage": "init",
            "tool_rounds": 0,
        },
        stream_mode=["messages", "updates", "custom"],
    ):
        if mode == "custom" and isinstance(chunk, dict):
            custom_events.append(chunk)
        elif mode == "updates" and isinstance(chunk, dict):
            update_nodes.extend(chunk.keys())
        elif mode == "messages":
            msg, _meta = chunk
            if isinstance(msg, AIMessageChunk) and isinstance(msg.content, str) and msg.content:
                token_chunks.append(msg.content)

    assert len(custom_events) >= 3
    assert custom_events[-1]["percent"] == 100
    assert "tools" in update_nodes
    assert "finalize_answer" in update_nodes
    assert len(token_chunks) >= 2
    full_answer = "".join(token_chunks)
    assert "order-gateway" in full_answer
    assert "OOMKilled" in full_answer


class _DelayBox:
    """共享可变延迟容器（绕过 Pydantic v2 对 list 字段的构造拷贝）。"""

    def __init__(self, seconds: float = 0.25) -> None:
        self.seconds = seconds


class _DelayedScriptedModel(ScriptedToolChatModel):
    """在异步推理前引入可控延迟，用于确定性验证超时熔断与并发幂等 409。"""

    delay_box: _DelayBox = Field(default_factory=_DelayBox)

    def set_delay(self, seconds: float) -> None:
        self.delay_box.seconds = seconds

    def bind_tools(self, tools: Any, *, tool_choice: str | None = None, **kwargs: Any) -> Any:
        return _DelayedScriptedModel(
            cursor=self.cursor,
            bound_tool_names=list(self.bound_tool_names),
            structured_responses=self.structured_responses,
            stream_chunk_size=self.stream_chunk_size,
            delay_box=self.delay_box,
        )

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.delay_box.seconds > 0:
            await asyncio.sleep(self.delay_box.seconds)
        return super()._generate(messages, stop=stop, run_manager=None, **kwargs)

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        if self.delay_box.seconds > 0:
            await asyncio.sleep(self.delay_box.seconds)
        async for chunk in super()._astream(messages, stop=stop, run_manager=run_manager, **kwargs):
            yield chunk


def _parse_sse_wire(body: str) -> tuple[list[dict[str, Any]], list[str]]:
    """解析标准 SSE 文本帧，返回事件对象列表与注释行列表。"""
    events: list[dict[str, Any]] = []
    comments: list[str] = []
    cur_event: str | None = None
    cur_id: str | None = None
    cur_data: list[str] = []

    for raw_line in body.replace("\r\n", "\n").split("\n"):
        if raw_line == "":
            if cur_event is not None or cur_data or cur_id is not None:
                data_str = "\n".join(cur_data)
                parsed: Any = data_str
                if data_str:
                    try:
                        parsed = json.loads(data_str)
                    except json.JSONDecodeError:
                        parsed = data_str
                events.append({"event": cur_event or "message", "id": cur_id, "data": parsed})
            cur_event = None
            cur_id = None
            cur_data = []
        elif raw_line.startswith(":"):
            comments.append(raw_line[1:].strip())
        elif raw_line.startswith("event:"):
            cur_event = raw_line[6:].strip()
        elif raw_line.startswith("id:"):
            cur_id = raw_line[3:].strip()
        elif raw_line.startswith("data:"):
            cur_data.append(raw_line[5:].lstrip(" "))
    return events, comments


def _build_single_turn_script(
    answer: str = "order-gateway 已定位 OOMKilled 根因。",
) -> ScriptedToolChatModel:
    return ScriptedToolChatModel.from_messages(
        [
            _tool_call_msg([("inspect_k8s_pod_health", {"service": "order-gateway"}, "c1")]),
            AIMessage(content=answer),
        ],
        stream_chunk_size=10,
    )


async def test_healthz_and_readyz_probes_with_degraded_redaction() -> None:
    """验证 /healthz 与 /readyz 探活、X-Request-ID 贯穿及后端故障 503 脱敏。"""
    settings = Settings(_env_file=None)
    async with open_async_cache_backend(settings=settings) as cache_backend:
        app = create_agent_app(
            model=_build_single_turn_script(),
            cache_backend=cache_backend,
            enable_observability=False,
            settings=settings,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            r_health = await client.get("/healthz", headers={"X-Request-ID": "req-custom-01"})
            assert r_health.status_code == 200
            assert r_health.headers["X-Request-ID"] == "req-custom-01"
            assert r_health.json()["status"] == "ok"

            r_ready = await client.get("/readyz")
            assert r_ready.status_code == 200
            assert r_ready.headers.get("X-Request-ID")
            assert r_ready.json()["status"] == "ready"
            assert r_ready.json()["cache_backend"] == "memory"

    class _BrokenCacheBackend:
        backend_name = "redis"

        async def ping(self) -> bool:
            raise RuntimeError("connect failed redis://:supersecret99@192.168.10.22:6379/0")

    broken_app = create_agent_app(
        model=_build_single_turn_script(),
        cache_backend=_BrokenCacheBackend(),  # type: ignore[arg-type]
        enable_observability=False,
        settings=settings,
    )
    async with (
        broken_app.router.lifespan_context(broken_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=broken_app),
            base_url="http://testserver",
        ) as client,
    ):
        r_down = await client.get("/readyz")
        assert r_down.status_code == 503
        assert r_down.headers.get("X-Request-ID")
        body_text = r_down.text
        assert "supersecret99" not in body_text
        assert "192.168.10.22" not in body_text


async def test_sse_stream_endpoint_emits_native_frames_and_timeout_error_redaction() -> None:
    """验证 POST /v1/agent/stream 原生 fastapi.sse 事件帧、保活注释及超时/异常脱敏 error 帧。"""
    settings = Settings(_env_file=None)
    demo_key = next(iter(DEFAULT_DEMO_TENANT_KEYS))

    async with open_async_cache_backend(settings=settings) as cache_backend:
        app = create_agent_app(
            model=_build_single_turn_script("【根因定位】连接池耗尽。【应急止血】扩容副本。"),
            cache_backend=cache_backend,
            enable_observability=False,
            settings=settings,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            resp = await client.post(
                "/v1/agent/stream",
                headers={"X-API-Key": demo_key},
                json={"service": "order-gateway", "query": "排查 order-gateway 延迟飙升"},
            )
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers["content-type"]
            assert resp.headers.get("X-Request-ID")
            assert resp.headers.get("X-Cache") == "MISS"
            assert resp.headers.get("X-RateLimit-Limit") == "10"
            assert resp.headers.get("X-RateLimit-Remaining") == "9"

            events, comments = _parse_sse_wire(resp.text)
            names = [e["event"] for e in events]
            assert "meta" in names
            assert "progress" in names
            assert "token" in names
            assert "done" in names
            assert comments, "应包含至少一条 SSE 保活注释行"
            done_evt = next(e for e in events if e["event"] == "done")
            assert "连接池耗尽" in done_evt["data"]["answer"]
            assert "inspect_k8s_pod_health" in done_evt["data"]["tools_called"]

            # 相同问题二次 SSE 流式命中规范化缓存 -> X-Cache: HIT
            resp_hit = await client.post(
                "/v1/agent/stream",
                headers={"X-API-Key": demo_key},
                json={"service": "order-gateway", "query": "排查 order-gateway 延迟飙升"},
            )
            assert resp_hit.status_code == 200
            assert resp_hit.headers.get("X-Cache") == "HIT"
            hit_events, _ = _parse_sse_wire(resp_hit.text)
            hit_done = next(e for e in hit_events if e["event"] == "done")
            assert hit_done["data"]["cache_hit"] is True

    # 超时熔断 -> 输出脱敏 event: error 帧
    slow_model = _DelayedScriptedModel.from_messages(
        [AIMessage(content="延迟响应")],
        stream_chunk_size=4,
    )
    slow_model.set_delay(0.25)
    async with open_async_cache_backend(settings=settings) as cache_backend:
        timeout_app = create_agent_app(
            model=slow_model,
            cache_backend=cache_backend,
            inference_timeout_seconds=0.05,
            enable_observability=False,
            settings=settings,
        )
        async with (
            timeout_app.router.lifespan_context(timeout_app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=timeout_app),
                base_url="http://testserver",
            ) as client,
        ):
            t_resp = await client.post(
                "/v1/agent/stream",
                headers={"X-API-Key": demo_key},
                json={"service": "order-gateway", "query": "触发超时"},
            )
            assert t_resp.status_code == 200
            t_events, _ = _parse_sse_wire(t_resp.text)
            err_evt = next(e for e in t_events if e["event"] == "error")
            assert err_evt["data"]["code"] == "inference_timeout"
            assert err_evt["data"]["request_id"] == t_resp.headers["X-Request-ID"]


async def test_invoke_cache_idempotency_rate_limit_auth_and_validation() -> None:
    """验证 /v1/agent/invoke 缓存 MISS->HIT、bypass_cache、幂等重放、限流 429、401 与 422。"""
    settings = Settings(_env_file=None)
    alpha_key = "demo-ops-key-alpha"
    beta_key = "demo-ops-key-beta"

    model = ScriptedToolChatModel.from_messages(
        [
            # 第 1 次 invoke (MISS)
            _tool_call_msg([("inspect_k8s_pod_health", {"service": "order-gateway"}, "m1")]),
            AIMessage(content="首次排查结果：OOMKilled 导致重启。"),
            # 第 3 次 invoke (bypass_cache=True -> MISS)
            _tool_call_msg([("query_gateway_latency", {"service": "order-gateway"}, "m2")]),
            AIMessage(content="强制回源最新结果：P99 为 940ms。"),
            # 第 4 次 invoke (tenant-beta 独立配额)
            AIMessage(content="tenant-beta 独立配额响应。"),
        ]
    )

    async with open_async_cache_backend(settings=settings) as cache_backend:
        app = create_agent_app(
            model=model,
            cache_backend=cache_backend,
            rate_limit_requests=4,
            rate_limit_window_seconds=60.0,
            max_query_chars=60,
            enable_observability=False,
            settings=settings,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            # 1. 鉴权失败 -> 401
            r_no_auth = await client.post(
                "/v1/agent/invoke",
                json={"service": "order-gateway", "query": "无密钥访问"},
            )
            assert r_no_auth.status_code == 401
            assert r_no_auth.headers.get("X-Request-ID")

            r_bad_auth = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": "invalid-key"},
                json={"service": "order-gateway", "query": "非法密钥访问"},
            )
            assert r_bad_auth.status_code == 401

            # 2. 超长输入 -> 422
            r_too_long = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": alpha_key},
                json={"service": "order-gateway", "query": "长" * 61},
            )
            assert r_too_long.status_code == 422
            assert r_too_long.headers.get("X-Request-ID")

            # 3. 首次调用 MISS + Idempotency-Key 落盘（配额 4 -> 剩余 3）
            r1 = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": alpha_key, "Idempotency-Key": "idem-order-001"},
                json={"service": "order-gateway", "query": "  排查   order-gateway  延迟 "},
            )
            assert r1.status_code == 200
            assert r1.headers["X-Cache"] == "MISS"
            assert r1.headers["X-Idempotent-Replay"] == "false"
            assert r1.headers["X-RateLimit-Remaining"] == "3"
            assert "OOMKilled" in r1.json()["answer"]

            # 4. 同 Idempotency-Key 重放 -> 直接回放完成态（配额剩余 2）
            r_replay = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": alpha_key, "Idempotency-Key": "idem-order-001"},
                json={"service": "order-gateway", "query": "重复提交的同一幂等键"},
            )
            assert r_replay.status_code == 200
            assert r_replay.headers["X-Idempotent-Replay"] == "true"
            assert r_replay.json()["idempotent_replay"] is True
            assert r_replay.json()["answer"] == r1.json()["answer"]

            # 5. 规范化查询命中缓存 HIT（无 Idempotency-Key，大小写/空格归一化，剩余 1）
            r_hit = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": alpha_key},
                json={"service": "ORDER-GATEWAY", "query": "排查 order-gateway 延迟"},
            )
            assert r_hit.status_code == 200
            assert r_hit.headers["X-Cache"] == "HIT"
            assert r_hit.json()["cache_hit"] is True
            assert r_hit.json()["answer"] == r1.json()["answer"]

            # 6. bypass_cache=True 绕过缓存强制回源 -> MISS（剩余 0）
            r_bypass = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": alpha_key},
                json={
                    "service": "order-gateway",
                    "query": "排查 order-gateway 延迟",
                    "bypass_cache": True,
                },
            )
            assert r_bypass.status_code == 200
            assert r_bypass.headers["X-Cache"] == "MISS"
            assert "940ms" in r_bypass.json()["answer"]
            assert r_bypass.headers["X-RateLimit-Remaining"] == "0"

            # 7. 第 5 次请求触发租户滑动窗口限流 -> 429 + Retry-After
            r_429 = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": alpha_key},
                json={"service": "order-gateway", "query": "触发限流"},
            )
            assert r_429.status_code == 429
            assert int(r_429.headers["Retry-After"]) >= 1
            assert r_429.headers["X-RateLimit-Remaining"] == "0"
            assert r_429.headers.get("X-Request-ID")

            # 8. 另一租户 tenant-beta 拥有独立限流配额，不受 alpha 限流影响
            r_beta = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": beta_key},
                json={"service": "billing-worker", "query": "检查 billing-worker"},
            )
            assert r_beta.status_code == 200
            assert r_beta.json()["tenant_id"] == "tenant-beta"
            assert r_beta.headers["X-RateLimit-Remaining"] == "3"


async def test_idempotency_concurrent_conflict_and_exception_redaction() -> None:
    """验证相同 Idempotency-Key 并发执行返回 409 Conflict，且异常经 redact_text 脱敏。"""
    settings = Settings(_env_file=None)
    alpha_key = "demo-ops-key-alpha"

    slow_model = _DelayedScriptedModel.from_messages([AIMessage(content="并发首请求完成。")])
    slow_model.set_delay(0.2)

    async with open_async_cache_backend(settings=settings) as cache_backend:
        app = create_agent_app(
            model=slow_model,
            cache_backend=cache_backend,
            enable_observability=False,
            settings=settings,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):

            async def _first() -> httpx.Response:
                return await client.post(
                    "/v1/agent/invoke",
                    headers={"X-API-Key": alpha_key, "Idempotency-Key": "idem-race-01"},
                    json={"service": "order-gateway", "query": "并发幂等请求"},
                )

            async def _second() -> httpx.Response:
                await asyncio.sleep(0.04)
                return await client.post(
                    "/v1/agent/invoke",
                    headers={"X-API-Key": alpha_key, "Idempotency-Key": "idem-race-01"},
                    json={"service": "order-gateway", "query": "并发幂等请求"},
                )

            res1, res2 = await asyncio.gather(_first(), _second())
            assert res1.status_code == 200
            assert res2.status_code == 409
            assert res2.headers.get("X-Request-ID")

    # 全局异常处理器脱敏验证（严禁透出密码 URI 与非回环 IP）
    boom_model = ScriptedToolChatModel.from_messages(
        [RuntimeError("upstream failure postgres://admin:topsecret42@10.20.30.40:5432/prod")]
    )
    async with open_async_cache_backend(settings=settings) as cache_backend:
        err_app = create_agent_app(
            model=boom_model,
            cache_backend=cache_backend,
            enable_observability=False,
            settings=settings,
        )
        async with (
            err_app.router.lifespan_context(err_app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=err_app, raise_app_exceptions=False),
                base_url="http://testserver",
            ) as client,
        ):
            r_err = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": alpha_key},
                json={"service": "order-gateway", "query": "触发上游脱敏异常"},
            )
            assert r_err.status_code == 500
            assert r_err.headers.get("X-Request-ID")
            assert "topsecret42" not in r_err.text
            assert "10.20.30.40" not in r_err.text

            # 同步验证 SSE 流式非超时异常同样输出脱敏 event: error 帧
            stream_boom = ScriptedToolChatModel.from_messages(
                [RuntimeError("stream fail redis://:streamsecret@192.168.88.9:6379/0")]
            )
            stream_err_app = create_agent_app(
                model=stream_boom,
                cache_backend=cache_backend,
                enable_observability=False,
                settings=settings,
            )
            async with (
                stream_err_app.router.lifespan_context(stream_err_app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=stream_err_app),
                    base_url="http://testserver",
                ) as s_client,
            ):
                r_serr = await s_client.post(
                    "/v1/agent/stream",
                    headers={"X-API-Key": alpha_key},
                    json={"service": "order-gateway", "query": "触发流式异常脱敏"},
                )
                assert r_serr.status_code == 200
                s_events, _ = _parse_sse_wire(r_serr.text)
                err_evt = next(e for e in s_events if e["event"] == "error")
                assert err_evt["data"]["code"] == "internal_error"
                assert "streamsecret" not in err_evt["data"]["message"]
                assert "192.168.88.9" not in err_evt["data"]["message"]


async def test_invoke_timeout_releases_idempotency_lock_and_multiturn_isolation() -> None:
    """验证 /invoke 超时 504 自动释放幂等锁支持重试、require_auth=False 与多轮工具隔离。"""
    settings = Settings(_env_file=None)
    timeout_then_ok = _DelayedScriptedModel.from_messages(
        [
            _tool_call_msg([("query_gateway_latency", {"service": "search-edge"}, "ok1")]),
            AIMessage(content="重试成功并完成推理。"),
        ]
    )
    timeout_then_ok.set_delay(0.6)

    async with open_async_cache_backend(settings=settings) as cache_backend:
        app = create_agent_app(
            model=timeout_then_ok,
            cache_backend=cache_backend,
            require_auth=False,
            inference_timeout_seconds=0.2,
            enable_observability=False,
            settings=settings,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            r_504 = await client.post(
                "/v1/agent/invoke",
                headers={"Idempotency-Key": "idem-timeout-retry"},
                json={"service": "search-edge", "query": "验证超时释锁"},
            )
            assert r_504.status_code == 504
            err_body = r_504.json()
            assert err_body["error"] == "http_504"
            assert err_body["request_id"] == r_504.headers["X-Request-ID"]

            # 放宽模型延迟后以同一 Idempotency-Key 重试，不应卡死在 409 Conflict
            timeout_then_ok.set_delay(0.0)
            r_ok = await client.post(
                "/v1/agent/invoke",
                headers={"Idempotency-Key": "idem-timeout-retry"},
                json={"service": "search-edge", "query": "验证超时释锁"},
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["tenant_id"] == "tenant-anonymous"
            assert "重试成功" in r_ok.json()["answer"]

        # 验证同 thread_id 跨轮复用时 tools_called 仅统计本轮工具，不混入上一轮工具
        two_turn_model = ScriptedToolChatModel.from_messages(
            [
                _tool_call_msg([("inspect_k8s_pod_health", {"service": "order-gateway"}, "t1")]),
                AIMessage(content="第一轮完成。"),
                _tool_call_msg([("query_gateway_latency", {"service": "order-gateway"}, "t2")]),
                AIMessage(content="第二轮完成。"),
            ]
        )
        mt_app = create_agent_app(
            model=two_turn_model,
            cache_backend=cache_backend,
            require_auth=False,
            enable_observability=False,
            settings=settings,
        )
        async with (
            mt_app.router.lifespan_context(mt_app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=mt_app),
                base_url="http://testserver",
            ) as client,
        ):
            t1 = await client.post(
                "/v1/agent/invoke",
                json={
                    "service": "order-gateway",
                    "query": "第一轮只查 Pod",
                    "thread_id": "shared-thread-01",
                },
            )
            assert t1.status_code == 200
            assert t1.json()["tools_called"] == ["inspect_k8s_pod_health"]

            t2 = await client.post(
                "/v1/agent/invoke",
                json={
                    "service": "order-gateway",
                    "query": "第二轮只查延迟",
                    "thread_id": "shared-thread-01",
                },
            )
            assert t2.status_code == 200
            assert t2.json()["tools_called"] == ["query_gateway_latency"]


async def test_run_gateway_demo_and_cli_offline_roundtrip() -> None:
    """验证 run_gateway_demo 与 lab-16-demo --offline 通过真实本地 Uvicorn 跑通 7 步验收。"""
    report = await run_gateway_demo(offline=True)
    assert report.mode == "offline"
    assert report.cache_backend == "memory"
    assert report.sse_keepalive_seen is True
    assert report.sse_event_counts.get("meta", 0) == 1
    assert report.sse_event_counts.get("token", 0) >= 2
    assert report.sse_event_counts.get("done", 0) == 1
    status_codes = [s.status_code for s in report.steps]
    assert status_codes == [200, 200, 200, 200, 200, 429, 401]


def test_demo_cli_offline_entrypoint_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    """验证 lab-16-demo --offline 命令行入口零退出码并输出关键护栏标识。"""
    exit_code = demo_main(["--offline"])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "429" in out
    assert "401" in out
    assert "X-Cache=HIT" in out


@pytest.mark.live
async def test_live_bailian_sse_and_optional_redis_resilience_smoke() -> None:
    """真网验证阿里云百炼流式 SSE 与条件外部 Redis 8 缓存限流联动（缺配置安全跳过）。"""
    cfg = get_settings()
    if not cfg.resolve_llm_api_key():
        pytest.skip("未配置阿里云百炼或 OpenAI 兼容模型密钥，跳过真网 SSE 冒烟。")

    enable_ext_storage = os.environ.get("LIVE_TEST_ENABLE_STORAGE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    use_external_redis = enable_ext_storage and resolve_cache_backend(cfg) == "redis"
    effective_cfg = (
        cfg if use_external_redis else cfg.model_copy(update={"storage_backend_mode": "local"})
    )

    run_id = uuid.uuid4().hex[:8]
    tenant_key = f"live-smoke-key-{run_id}"
    tenant_id = f"tenant-live-{run_id}"
    key_prefix = f"{effective_cfg.redis_key_prefix}lab16live:{run_id}:"

    async with open_async_cache_backend(
        settings=effective_cfg,
        key_prefix=key_prefix,
    ) as cache_backend:
        app = create_agent_app(
            tier="fast",
            cache_backend=cache_backend,
            tenant_api_keys={tenant_key: tenant_id},
            rate_limit_requests=2,
            rate_limit_window_seconds=30.0,
            cache_ttl_seconds=30.0,
            inference_timeout_seconds=45.0,
            enable_observability=False,
            settings=effective_cfg,
        )
        try:
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                    timeout=60.0,
                ) as client,
            ):
                r_ready = await client.get("/readyz")
                assert r_ready.status_code == 200
                expected_backend = "redis" if use_external_redis else "memory"
                assert r_ready.json()["cache_backend"] == expected_backend

                r_sse = await client.post(
                    "/v1/agent/stream",
                    headers={"X-API-Key": tenant_key},
                    json={
                        "service": "order-gateway",
                        "query": "简明排查 order-gateway Pod 状态与网关延迟并给止血建议。",
                    },
                )
                assert r_sse.status_code == 200
                assert r_sse.headers.get("X-Cache") == "MISS"
                events, comments = _parse_sse_wire(r_sse.text)
                assert comments
                done_evt = next(e for e in events if e["event"] == "done")
                assert len(str(done_evt["data"]["answer"]).strip()) > 10

                # 二次同类查询命中规范化缓存 HIT（验证百炼流式落盘 + Redis/内存命中）
                r_hit = await client.post(
                    "/v1/agent/invoke",
                    headers={"X-API-Key": tenant_key},
                    json={
                        "service": "ORDER-GATEWAY",
                        "query": "简明排查 order-gateway Pod 状态与网关延迟并给止血建议。",
                    },
                )
                assert r_hit.status_code == 200
                assert r_hit.headers["X-Cache"] == "HIT"
                assert r_hit.json()["cache_hit"] is True

                # 第 3 次请求验证外部 Redis 8 / 内存滑动窗口限流 429 + Retry-After
                r_429 = await client.post(
                    "/v1/agent/invoke",
                    headers={"X-API-Key": tenant_key},
                    json={"service": "order-gateway", "query": "触发限流验证"},
                )
                assert r_429.status_code == 429
                assert int(r_429.headers["Retry-After"]) >= 1
        finally:
            # 外部 Redis 模式下仅主动清理本次冒烟写入的临时业务键（严禁 FLUSH*）
            if use_external_redis:
                from lab_16_serving_and_resilience.app import build_normalized_cache_key

                ck = build_normalized_cache_key(
                    tenant_id,
                    "order-gateway",
                    "简明排查 order-gateway Pod 状态与网关延迟并给止血建议。",
                )
                await cache_backend.delete(ck)
                await cache_backend.delete(f"ratelimit:lab16:tenant:{tenant_id}")
