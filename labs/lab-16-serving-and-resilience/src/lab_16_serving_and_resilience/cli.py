"""Lab 16 服务化启动（lab-16-serve）与全链路自包含演示（lab-16-demo）CLI。

- `lab-16-serve`：以 Uvicorn 启动生产级 FastAPI 原生 SSE 网关，暴露 `/docs`、`/v1/agent/stream`、
  `/v1/agent/invoke`、`/healthz` 与 `/readyz`；
- `lab-16-demo`：在本地随机空闲端口自包含起停 Uvicorn 实例，依次真实请求探活、SSE 流式帧、
  规范化缓存 `MISS -> HIT`、`Idempotency-Key` 幂等重放、滑动窗口 `429` 限流与 `401` 鉴权拦截，
  并在 Rich 终端中输出脱敏、96 列零截断实证报表。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import time
import uuid
from collections.abc import Sequence
from contextlib import suppress

import httpx
import uvicorn
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from pydantic import BaseModel, Field
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from lab_16_serving_and_resilience.app import create_agent_app
from lab_16_serving_and_resilience.schemas import ModelTier
from langchain_learning import (
    ScriptedToolChatModel,
    Settings,
    get_settings,
    redact_text,
    resolve_cache_backend,
)


class DemoStepRecord(BaseModel):
    """单步网关实跑验收记录。"""

    step: str
    endpoint: str
    status_code: int
    key_headers: str
    latency_ms: float
    outcome: str


class GatewayDemoReport(BaseModel):
    """`run_gateway_demo` 端到端实跑汇总报告。"""

    mode: str
    model_label: str
    cache_backend: str
    sse_event_counts: dict[str, int] = Field(default_factory=dict)
    sse_keepalive_seen: bool = False
    sse_answer_preview: str = ""
    invoke_miss_ms: float = 0.0
    invoke_hit_ms: float = 0.0
    steps: list[DemoStepRecord] = Field(default_factory=list)


def _allocate_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _configure_windows_event_loop_if_needed() -> None:
    """在 Windows 下配置 SelectorEventLoop，兼容外部 PostgreSQL 异步检查点驱动。"""
    if sys.platform == "win32":
        policy_cls = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
        if policy_cls is not None:
            asyncio.set_event_loop_policy(policy_cls())


def _build_console() -> Console:
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _parse_sse_stats(raw_body: str) -> tuple[dict[str, int], bool, str]:
    counts: dict[str, int] = {}
    keepalive = False
    answer = ""
    cur_event: str | None = None
    cur_data: list[str] = []

    for line in raw_body.replace("\r\n", "\n").split("\n"):
        if line == "":
            if cur_event is not None or cur_data:
                ev = cur_event or "message"
                counts[ev] = counts.get(ev, 0) + 1
                if ev == "done" and cur_data:
                    with suppress(json.JSONDecodeError):
                        payload = json.loads("\n".join(cur_data))
                        answer = str(payload.get("answer") or "")
            cur_event = None
            cur_data = []
        elif line.startswith(":"):
            keepalive = True
        elif line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            cur_data.append(line[5:].lstrip(" "))
    return counts, keepalive, answer


def _build_offline_demo_model() -> ScriptedToolChatModel:
    """构造离线演示专用测试替身（覆盖 1 次流式排障 + 1 次同步排障，其余命中缓存/幂等）。"""
    return ScriptedToolChatModel.from_messages(
        [
            # 第 1 次：POST /v1/agent/stream (order-gateway)
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "inspect_k8s_pod_health",
                        "args": {"service": "order-gateway"},
                        "id": "demo_t1",
                        "type": "tool_call",
                    },
                    {
                        "name": "query_gateway_latency",
                        "args": {"service": "order-gateway"},
                        "id": "demo_t2",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(
                content=(
                    "【根因定位】order-gateway 近 15 分钟发生 2 次 OOMKilled 重启且连接池饱和 95%，"
                    "导致 P99 延迟升至 940ms。\n"
                    "【应急止血】上调内存限额至 1Gi 并扩容副本，同步开启网关缓存与租户限流削峰。"
                )
            ),
            # 第 2 次：POST /v1/agent/invoke (search-edge)
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "query_gateway_latency",
                        "args": {"service": "search-edge"},
                        "id": "demo_t3",
                        "type": "tool_call",
                    },
                    {
                        "name": "fetch_service_runbook",
                        "args": {"topic": "search-edge"},
                        "id": "demo_t4",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(
                content=(
                    "【根因定位】search-edge CPU 达 89.4% 且 P99 为 310ms，存在高频重复查询热点。\n"
                    "【应急止血】开启 120s 规范化响应缓存并触发 HPA 水平扩容。"
                )
            ),
        ],
        stream_chunk_size=18,
    )


async def run_gateway_demo(
    *,
    offline: bool = False,
    tier: ModelTier = "fast",
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
) -> GatewayDemoReport:
    """在本地随机空闲端口自包含起停 Uvicorn，完成 6 项生产弹性与安全边界实跑验收。"""
    if offline:
        cfg = (
            settings.model_copy(update={"storage_backend_mode": "local"})
            if settings is not None
            else Settings(_env_file=None, storage_backend_mode="local")
        )
        active_model: BaseChatModel | None = model or _build_offline_demo_model()
        model_label = "ScriptedToolChatModel (Offline)"
    else:
        cfg = settings or get_settings()
        active_model = model
        model_label = cfg.llm_fast_model if tier == "fast" else cfg.llm_smart_model

    # 每次运行使用隔离演示租户 ID 与短 TTL，确保在持久外部 Redis 8 上重复运行始终干净可复现
    run_suffix = uuid.uuid4().hex[:6]
    demo_api_key = f"demo-ops-key-{run_suffix}"
    demo_tenant_id = f"tenant-demo-{run_suffix}"

    app = create_agent_app(
        model=active_model,
        tier=tier,
        tenant_api_keys={demo_api_key: demo_tenant_id},
        rate_limit_requests=4,
        rate_limit_window_seconds=30.0,
        cache_ttl_seconds=30.0,
        inference_timeout_seconds=45.0,
        enable_observability=not offline,
        settings=cfg,
    )

    port = _allocate_free_port()
    uv_config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(uv_config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    serve_task = asyncio.create_task(server.serve())

    base_url = f"http://127.0.0.1:{port}"
    steps: list[DemoStepRecord] = []
    cache_backend_name = resolve_cache_backend(cfg)

    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            trust_env=False,
            timeout=60.0,
        ) as client:
            # 等待本地 Uvicorn 启动并完成 lifespan
            deadline = time.monotonic() + 15.0
            while not server.started:
                if serve_task.done():
                    exc = serve_task.exception()
                    raise RuntimeError(f"本地 Uvicorn 网关启动失败：{exc}")
                if time.monotonic() > deadline:
                    raise TimeoutError("本地 Uvicorn 网关启动超时。")
                await asyncio.sleep(0.05)

            # 1. /healthz + /readyz 探活
            t0 = time.perf_counter()
            r_health = await client.get("/healthz")
            r_ready = await client.get("/readyz")
            probe_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            ready_json = r_ready.json()
            cache_backend_name = str(ready_json.get("cache_backend") or cache_backend_name)
            health_status = r_health.json().get("status")
            ready_status = ready_json.get("status")
            steps.append(
                DemoStepRecord(
                    step="1. 存活就绪探活",
                    endpoint="GET /healthz + /readyz",
                    status_code=r_ready.status_code,
                    key_headers=f"backend={cache_backend_name}",
                    latency_ms=probe_ms,
                    outcome=f"health={health_status} / ready={ready_status}",
                )
            )

            # 2. POST /v1/agent/stream 原生 SSE 流式输出（配额 4 -> 3）
            t0 = time.perf_counter()
            r_stream = await client.post(
                "/v1/agent/stream",
                headers={"X-API-Key": demo_api_key},
                json={
                    "service": "order-gateway",
                    "query": "请检查 order-gateway Pod 状态与网关延迟，给出根因和止血建议。",
                },
            )
            stream_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            sse_counts, keepalive_seen, sse_answer = _parse_sse_stats(r_stream.text)
            steps.append(
                DemoStepRecord(
                    step="2. 原生 SSE 流式",
                    endpoint="POST /v1/agent/stream",
                    status_code=r_stream.status_code,
                    key_headers=(
                        f"X-Cache={r_stream.headers.get('X-Cache', '-')} "
                        f"RL={r_stream.headers.get('X-RateLimit-Remaining', '-')}/4"
                    ),
                    latency_ms=stream_ms,
                    outcome=(
                        f"token={sse_counts.get('token', 0)} "
                        f"prog={sse_counts.get('progress', 0)} "
                        f"ping={'Y' if keepalive_seen else 'N'}"
                    ),
                )
            )

            # 3. POST /v1/agent/invoke 首次推理 MISS + 写入幂等键（配额 3 -> 2）
            idem_key = f"idem-demo-{run_suffix}"
            t0 = time.perf_counter()
            r_miss = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": demo_api_key, "Idempotency-Key": idem_key},
                json={
                    "service": "search-edge",
                    "query": "排查 search-edge 延迟波动并给出缓存与扩容建议。",
                },
            )
            miss_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            steps.append(
                DemoStepRecord(
                    step="3. 首次推理 MISS",
                    endpoint="POST /v1/agent/invoke",
                    status_code=r_miss.status_code,
                    key_headers=(
                        f"X-Cache={r_miss.headers.get('X-Cache', '-')} "
                        f"RL={r_miss.headers.get('X-RateLimit-Remaining', '-')}/4"
                    ),
                    latency_ms=miss_ms,
                    outcome="写入规范化缓存与幂等结果",
                )
            )

            # 4. 相同 Idempotency-Key 幂等重放（配额 2 -> 1）
            t0 = time.perf_counter()
            r_idem = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": demo_api_key, "Idempotency-Key": idem_key},
                json={
                    "service": "search-edge",
                    "query": "排查 search-edge 延迟波动并给出缓存与扩容建议。",
                },
            )
            idem_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            steps.append(
                DemoStepRecord(
                    step="4. 幂等键防重回放",
                    endpoint="POST /v1/agent/invoke",
                    status_code=r_idem.status_code,
                    key_headers=(
                        f"Replay={r_idem.headers.get('X-Idempotent-Replay', '-')} "
                        f"RL={r_idem.headers.get('X-RateLimit-Remaining', '-')}/4"
                    ),
                    latency_ms=idem_ms,
                    outcome="零模型调用重放已落盘结果",
                )
            )

            # 5. 空白/大小写归一化请求命中响应缓存 HIT（配额 1 -> 0）
            t0 = time.perf_counter()
            r_hit = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": demo_api_key},
                json={
                    "service": "SEARCH-EDGE",
                    "query": "  排查   search-edge 延迟波动并给出缓存与扩容建议。 ",
                },
            )
            hit_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            steps.append(
                DemoStepRecord(
                    step="5. 规范化缓存 HIT",
                    endpoint="POST /v1/agent/invoke",
                    status_code=r_hit.status_code,
                    key_headers=(
                        f"X-Cache={r_hit.headers.get('X-Cache', '-')} "
                        f"RL={r_hit.headers.get('X-RateLimit-Remaining', '-')}/4"
                    ),
                    latency_ms=hit_ms,
                    outcome="命中规范化缓存免模型开销",
                )
            )

            # 6. 超出租户滑动窗口配额 -> 429 + Retry-After
            t0 = time.perf_counter()
            r_429 = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": demo_api_key},
                json={"service": "search-edge", "query": "第 5 次请求触发滑动窗口限流"},
            )
            rl_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            steps.append(
                DemoStepRecord(
                    step="6. 滑动窗口限流",
                    endpoint="POST /v1/agent/invoke",
                    status_code=r_429.status_code,
                    key_headers=f"Retry-After={r_429.headers.get('Retry-After', '-')}s RL=0/4",
                    latency_ms=rl_ms,
                    outcome="滑动窗口拦截超额请求",
                )
            )

            # 7. 非法 X-API-Key -> 401 鉴权拒绝
            t0 = time.perf_counter()
            r_401 = await client.post(
                "/v1/agent/invoke",
                headers={"X-API-Key": "invalid-demo-key"},
                json={"service": "order-gateway", "query": "未授权探测"},
            )
            auth_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            req_401 = r_401.headers.get("X-Request-ID", "-")
            steps.append(
                DemoStepRecord(
                    step="7. 边界鉴权拦截",
                    endpoint="POST /v1/agent/invoke",
                    status_code=r_401.status_code,
                    key_headers=f"req={req_401}",
                    latency_ms=auth_ms,
                    outcome="拒绝非法 Key 并贯穿追踪头",
                )
            )

        return GatewayDemoReport(
            mode="offline" if offline else "live",
            model_label=model_label,
            cache_backend=cache_backend_name,
            sse_event_counts=sse_counts,
            sse_keepalive_seen=keepalive_seen,
            sse_answer_preview=redact_text(sse_answer, settings=cfg),
            invoke_miss_ms=miss_ms,
            invoke_hit_ms=hit_ms,
            steps=steps,
        )
    finally:
        server.should_exit = True
        with suppress(Exception):
            await asyncio.wait_for(serve_task, timeout=10.0)


def _render_demo_report(console: Console, report: GatewayDemoReport) -> None:
    speedup = (
        f"{report.invoke_miss_ms / max(report.invoke_hit_ms, 0.1):.0f}x"
        if report.invoke_miss_ms > 0
        else "-"
    )
    console.print(
        Panel(
            f"[bold cyan]运行模式[/bold cyan]：{report.mode}  "
            f"[bold cyan]推理模型[/bold cyan]：{escape(report.model_label)}  "
            f"[bold cyan]缓存限流后端[/bold cyan]：[bold green]{escape(report.cache_backend)}"
            "[/bold green]\n"
            f"[bold cyan]SSE 帧统计[/bold cyan]：meta={report.sse_event_counts.get('meta', 0)}  "
            f"progress={report.sse_event_counts.get('progress', 0)}  "
            f"token={report.sse_event_counts.get('token', 0)}  "
            f"done={report.sse_event_counts.get('done', 0)}  "
            f"keepalive={'Y' if report.sse_keepalive_seen else 'N'}\n"
            f"[bold cyan]缓存加速[/bold cyan]：MISS {report.invoke_miss_ms:.1f}ms -> "
            f"HIT {report.invoke_hit_ms:.1f}ms（约 [bold yellow]{speedup}[/bold yellow] 加速）",
            title="Lab 16 · FastAPI 原生 SSE 网关与 Redis 8 弹性护栏实跑验收",
            border_style="cyan",
            box=box.SQUARE,
        )
    )

    table = Table(
        title="端到端 7 步生产护栏验收明细（Uvicorn 真实 HTTP + SSE 回路）",
        box=box.SQUARE,
        expand=True,
    )
    table.add_column("步骤", style="cyan", no_wrap=True)
    table.add_column("状态", justify="center", no_wrap=True)
    table.add_column("关键响应头", no_wrap=True)
    table.add_column("耗时", justify="right", no_wrap=True)
    table.add_column("验收结论")

    for rec in report.steps:
        if 200 <= rec.status_code < 300:
            code_markup = f"[bold green]{rec.status_code}[/bold green]"
        elif rec.status_code in (401, 409, 422, 429):
            code_markup = f"[bold yellow]{rec.status_code}[/bold yellow]"
        else:
            code_markup = f"[bold red]{rec.status_code}[/bold red]"
        table.add_row(
            escape(rec.step),
            code_markup,
            escape(rec.key_headers),
            f"{rec.latency_ms:.1f}ms",
            escape(rec.outcome),
        )
    console.print(table)

    if report.sse_answer_preview:
        console.print(
            Panel(
                escape(report.sse_answer_preview),
                title="POST /v1/agent/stream 实时拼装排障结论（order-gateway）",
                border_style="green",
                box=box.SQUARE,
            )
        )


def demo_main(argv: Sequence[str] | None = None) -> int:
    """`lab-16-demo` 命令行入口。"""
    parser = argparse.ArgumentParser(
        prog="lab-16-demo",
        description="Lab 16：自包含启停 Uvicorn，顺序演示探活、原生 SSE、缓存、幂等、限流与鉴权",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="使用离线测试替身与内存缓存后端运行（零外网）",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="fast",
        help="真网模式下使用的模型档位（默认 fast）",
    )
    args = parser.parse_args(argv)
    _configure_windows_event_loop_if_needed()
    report = asyncio.run(run_gateway_demo(offline=args.offline, tier=args.tier))
    _render_demo_report(_build_console(), report)
    return 0


def serve_main(argv: Sequence[str] | None = None) -> int:
    """`lab-16-serve` 命令行入口：启动常驻 Uvicorn FastAPI 原生 SSE 网关。"""
    parser = argparse.ArgumentParser(
        prog="lab-16-serve",
        description="Lab 16：启动 FastAPI 原生 SSE 流式 Agent 微服务网关",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8016, help="监听端口（默认 8016）")
    parser.add_argument("--tier", choices=("fast", "smart"), default="fast", help="模型档位")
    parser.add_argument("--rate-limit", type=int, default=10, help="每分钟每租户最大请求数")
    parser.add_argument("--no-auth", action="store_true", help="本地调试时关闭 X-API-Key 鉴权")
    args = parser.parse_args(argv)

    _configure_windows_event_loop_if_needed()
    app = create_agent_app(
        tier=args.tier,
        require_auth=not args.no_auth,
        rate_limit_requests=args.rate_limit,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0
