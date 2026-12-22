"""OpsPilot FastAPI 两段式 SSE 网关、内嵌双模 Web 控制台与 langgraph dev 回归测试。

默认通过 ASGI 异步测试客户端与离线测试替身 100% 离线验证工单 #41 全部公开契约：
1. `capstone/langgraph.json` 经 `langgraph-cli` 官方校验器与无参工厂实例化验证；
2. `/healthz`、`/readyz`（含降级 503 脱敏）、纯 ASGI `X-Request-ID` 与 `/api/v1/scenarios`；
3. `GET /` 单文件零构建亮/暗双模 Web 控制台响应结构与安全约束；
4. 网关防线：`X-API-Key`（401）、输入字数上限（422）、滑动窗口限流（429）、
   请求级 `Idempotency-Key`（409 与 `X-Idempotent-Replay: true` 帧重放）及全局异常脱敏；
5. 两段式 SSE：`/stream` 命中中断收束 -> `GET /{thread_id}` 刷新恢复 -> 非法 422 无损 ->
   `/resume` 批准/驳回重规划/受控编辑续流至 `done`；低置信场景直达 `escalated`；
6. `@pytest.mark.live` 锁定本地存储验证真实阿里云百炼两段式 SSE 端到端闭环。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import inspect
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage
from langgraph_cli.config import validate_config_file

from langchain_learning import (
    DeterministicEmbeddings,
    LocalLexicalReranker,
    ScriptedToolChatModel,
    Settings,
    get_settings,
)
from opspilot.gateway import (
    DEFAULT_DEMO_TENANT_KEYS,
    create_opspilot_app,
)
from opspilot.graph import EXPECTED_GRAPH_NODES, make_langgraph_dev_graph
from opspilot.schemas import TelemetryFinding, TriageBrief
from opspilot.subgraphs import RunbookGradeDecision

CAPSTONE_ROOT = Path(__file__).resolve().parents[1]
DEMO_API_KEY = next(iter(DEFAULT_DEMO_TENANT_KEYS))


def _parse_sse_wire(body: str) -> tuple[list[dict[str, Any]], list[str]]:
    """解析标准 SSE 响应体，返回事件帧列表与注释行列表。"""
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


def _build_payment_models(
    *,
    incident_id: str,
    planner_drafts: list[dict[str, Any]],
) -> tuple[
    ScriptedToolChatModel,
    ScriptedToolChatModel,
    ScriptedToolChatModel,
    ScriptedToolChatModel,
]:
    triage_model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            TriageBrief(
                incident_id=incident_id,
                service="payment-gateway",
                severity="P0",
                suspected_domain="database-connection-pool",
                recalled_postmortems=[],
                investigation_focus=["核查近期发布版本", "检索连接池耗尽回滚手册"],
            )
        ],
    )
    telemetry_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "telemetry_get_service_health",
                        "args": {"service": "payment-gateway"},
                        "id": "gw_h1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="payment-gateway 当前 v2.18.4 状态 critical，P99=1920ms。"),
        ],
        structured_responses=[
            TelemetryFinding(
                service="payment-gateway",
                health_status="critical",
                p99_latency_ms=1920,
                error_rate_pct=14.8,
                active_version="v2.18.4",
                recent_deployment="v2.18.4",
                key_errors=["ERR_PG_POOL_EXHAUSTED"],
                summary="上线 v2.18.4 后连接池耗尽，状态 critical。",
            )
        ],
        stream_chunk_size=16,
    )
    runbook_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=RunbookGradeDecision(
                    relevant=True,
                    confidence=0.95,
                    gap_note="",
                    recommended_action="rollback_release",
                    key_steps=["立即执行 rollback_release 回滚至 v2.18.3"],
                    summary="命中支付网关连接池耗尽 Runbook。",
                ).model_dump_json()
            )
        ]
    )
    planner_model = ScriptedToolChatModel.from_messages(
        [AIMessage(content=json.dumps(d, ensure_ascii=False)) for d in planner_drafts]
    )
    return triage_model, telemetry_model, runbook_model, planner_model


@asynccontextmanager
async def _open_test_client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    """同时触发 FastAPI ASGI lifespan 与 httpx.AsyncClient 闭环托管。"""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


async def test_langgraph_json_and_dev_factory_offline(
    isolated_local_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验 capstone/langgraph.json 官方合法性，以及无参图工厂实例化不携带自定义持久化。"""
    _ = isolated_local_settings
    config_path = CAPSTONE_ROOT / "langgraph.json"
    assert config_path.is_file()
    validated = validate_config_file(config_path)
    assert "opspilot" in validated["graphs"]
    assert validated["graphs"]["opspilot"].endswith(":make_langgraph_dev_graph")

    # 确认工厂签名支持 0 必填参数，供 langgraph dev 直接装载
    sig = inspect.signature(make_langgraph_dev_graph)
    required = [
        p
        for p in sig.parameters.values()
        if p.default is inspect.Parameter.empty
        and p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]
    assert required == []

    monkeypatch.setenv("OPSPILOT_STUDIO_OFFLINE", "true")
    monkeypatch.setenv("STORAGE_BACKEND_MODE", "local")
    monkeypatch.setenv("STORAGE_LOCAL_DIR", str(tmp_path / "studio-data"))

    async with make_langgraph_dev_graph() as graph:
        assert graph.checkpointer is None
        assert graph.store is None
        assert set(graph.nodes) >= EXPECTED_GRAPH_NODES


async def test_healthz_readyz_request_id_and_degraded_redaction(
    isolated_local_settings: Settings,
    tmp_path: Path,
) -> None:
    """验证 /healthz、/readyz、无缓冲 X-Request-ID 贯穿与后端异常 503 脱敏。"""
    app = create_opspilot_app(
        settings=isolated_local_settings,
        offline=True,
        data_dir=tmp_path / "gw-health",
    )
    async with _open_test_client(app) as client:
        resp_h = await client.get("/healthz", headers={"X-Request-ID": "req-ops-probe-01"})
        assert resp_h.status_code == 200
        assert resp_h.headers["X-Request-ID"] == "req-ops-probe-01"
        assert resp_h.json()["status"] == "ok"

        resp_r = await client.get("/readyz")
        assert resp_r.status_code == 200
        assert resp_r.headers["X-Request-ID"].startswith("req-")
        ready_body = resp_r.json()
        assert ready_body["status"] == "ready"
        assert ready_body["mcp_tool_count"] >= 5

        # 模拟缓存后端探活抛出包含敏感认证 URI 与非回环 IP 的异常 -> 503 且强制脱敏
        async def _broken_ping() -> bool:
            raise ConnectionError("dial tcp 10.88.77.66:6379 auth redis://:demoPass123@10.88.77.66")

        app.state.gateway_runtime.ops_runtime.cache_backend.ping = _broken_ping  # type: ignore[method-assign]
        resp_503 = await client.get("/readyz")
        assert resp_503.status_code == 503
        degraded = resp_503.json()
        assert degraded["status"] == "not_ready"
        assert "10.88.77.66" not in degraded["detail"]
        assert "demoPass123" not in degraded["detail"]


async def test_web_console_root_and_scenarios_api(
    isolated_local_settings: Settings,
    tmp_path: Path,
) -> None:
    """验证 GET / 返回零构建单文件双模控制台，以及 /api/v1/scenarios 返回 3 条内置剧本。"""
    app = create_opspilot_app(
        settings=isolated_local_settings,
        offline=True,
        data_dir=tmp_path / "gw-console",
    )
    async with _open_test_client(app) as client:
        resp = await client.get("/")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]
        assert "X-Request-ID" in resp.headers
        html = resp.text
        assert '<meta name="color-scheme" content="light dark">' in html
        assert "vitepress-theme-appearance" in html
        assert "opspilot-color-scheme" in html
        assert "/api/v1/incidents/stream" in html
        assert "/resume" in html
        assert ":user-invalid" in html
        assert "https://cdn" not in html

        scen_resp = await client.get("/api/v1/scenarios")
        assert scen_resp.status_code == 200
        scenarios = scen_resp.json()["scenarios"]
        names = {item["scenario"] for item in scenarios}
        assert names == {"standard-rollback", "replan-and-edit", "memory-and-escalate"}


async def test_security_boundaries_auth_length_rate_limit_and_idempotency(
    isolated_local_settings: Settings,
    tmp_path: Path,
) -> None:
    """验证 401 鉴权、422 长度上限、429 滑动窗口限流与请求级 Idempotency-Key 409/重放。"""
    triage_m, tele_m, rb_m, plan_m = _build_payment_models(
        incident_id="INC-SEC-001",
        planner_drafts=[
            {
                "action": "rollback_release",
                "params": {"target_version": "v2.18.3"},
                "risk_level": "high",
                "requires_execution": True,
                "rationale": "回滚至稳定版 v2.18.3。",
                "rollback_steps": ["异常升级值班主管"],
            }
        ],
    )
    app = create_opspilot_app(
        settings=isolated_local_settings,
        embeddings=DeterministicEmbeddings(dimensions=64),
        reranker=LocalLexicalReranker(top_n=2),
        triage_model=triage_m,
        telemetry_model=tele_m,
        runbook_model=rb_m,
        planner_model=plan_m,
        data_dir=tmp_path / "gw-sec",
        rate_limit_requests=3,
        rate_limit_window_seconds=60.0,
        max_summary_chars=120,
    )
    async with _open_test_client(app) as client:
        # 1. 缺凭据 / 错误凭据 -> 401
        r_401 = await client.post(
            "/api/v1/incidents/stream",
            json={
                "incident_id": "INC-SEC-001",
                "service": "payment-gateway",
                "alert_summary": "连接池耗尽",
                "severity": "P0",
            },
        )
        assert r_401.status_code == 401
        assert r_401.json()["error"] == "http_401"
        assert "X-Request-ID" in r_401.headers

        # 2. 超长告警摘要与过短 incident_id -> 422 且不消耗限流配额、不泄漏幂等锁
        r_422 = await client.post(
            "/api/v1/incidents/stream",
            headers={"X-API-Key": DEMO_API_KEY, "Idempotency-Key": "idem-bad-422"},
            json={
                "incident_id": "INC-SEC-001",
                "service": "payment-gateway",
                "alert_summary": "A" * 150,
                "severity": "P0",
            },
        )
        assert r_422.status_code == 422
        assert r_422.json()["error"] == "http_422"

        r_short_id = await client.post(
            "/api/v1/incidents/stream",
            headers={"X-API-Key": DEMO_API_KEY, "Idempotency-Key": "idem-short-id"},
            json={
                "incident_id": "AB",
                "service": "payment-gateway",
                "alert_summary": "payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                "severity": "P0",
            },
        )
        assert r_short_id.status_code == 422
        from opspilot.gateway import build_http_idempotency_key

        cache_backend = app.state.gateway_runtime.ops_runtime.cache_backend
        short_key = build_http_idempotency_key("tenant-sre", "stream", "idem-short-id")
        assert await cache_backend.get_idempotency(short_key) is None

        # 3. 预占并发幂等锁 -> 409 Conflict（消耗第 1 次限流配额）
        idem_raw = "idem-req-001"
        storage_idem_key = build_http_idempotency_key("tenant-sre", "stream", idem_raw)
        assert await cache_backend.acquire_idempotency(storage_idem_key) is True
        r_409 = await client.post(
            "/api/v1/incidents/stream",
            headers={"X-API-Key": DEMO_API_KEY, "Idempotency-Key": idem_raw},
            json={
                "incident_id": "INC-SEC-001",
                "service": "payment-gateway",
                "alert_summary": "payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                "severity": "P0",
            },
        )
        assert r_409.status_code == 409
        assert await cache_backend.delete(f"idempotency:{storage_idem_key}") is True

        # 4. 首次携带 Idempotency-Key 正常流式到 interrupt（消耗第 2 次配额）
        r_first = await client.post(
            "/api/v1/incidents/stream",
            headers={"X-API-Key": DEMO_API_KEY, "Idempotency-Key": idem_raw},
            json={
                "incident_id": "INC-SEC-001",
                "service": "payment-gateway",
                "alert_summary": "payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                "severity": "P0",
            },
        )
        assert r_first.status_code == 200
        assert r_first.headers.get("X-Idempotent-Replay") == "false"
        first_events, _ = _parse_sse_wire(r_first.text)
        assert any(ev["event"] == "interrupt" for ev in first_events)

        # 5. 同 Idempotency-Key 重放：命中缓存直接重放已录 SSE 帧，不重复跑图（消耗第 3 次配额）
        r_replay = await client.post(
            "/api/v1/incidents/stream",
            headers={"X-API-Key": DEMO_API_KEY, "Idempotency-Key": idem_raw},
            json={
                "incident_id": "INC-SEC-001",
                "service": "payment-gateway",
                "alert_summary": "payment-gateway 报 ERR_PG_POOL_EXHAUSTED",
                "severity": "P0",
            },
        )
        assert r_replay.status_code == 200
        assert r_replay.headers.get("X-Idempotent-Replay") == "true"
        replay_events, _ = _parse_sse_wire(r_replay.text)
        assert any(ev["event"] == "interrupt" for ev in replay_events)
        assert len(plan_m.invocations) == 1

        # 6. 超出限流配额（第 4 次有效请求） -> 429 + Retry-After + X-RateLimit-*
        r_429 = await client.get(
            "/api/v1/incidents/opspilot:INC-SEC-001",
            headers={"X-API-Key": DEMO_API_KEY},
        )
        assert r_429.status_code == 429
        assert int(r_429.headers["Retry-After"]) >= 1
        assert r_429.headers["X-RateLimit-Limit"] == "3"
        assert r_429.headers["X-RateLimit-Remaining"] == "0"

        # 7. 全局未捕获 500 异常脱敏：屏蔽认证 URI 与非回环 IP（换另一租户避开限流）
        audit_key = "opspilot-audit-key"

        async def _boom_state(_config: Any) -> Any:
            raise RuntimeError("backend crash postgresql://ops:secretPass99@10.77.66.55:5432/ops")

        app.state.gateway_runtime.shared_graph.aget_state = _boom_state  # type: ignore[method-assign]
        r_500 = await client.get(
            "/api/v1/incidents/opspilot:INC-SEC-001",
            headers={"X-API-Key": audit_key},
        )
        assert r_500.status_code == 500
        err_500 = r_500.json()
        assert err_500["error"] == "internal_server_error"
        assert "10.77.66.55" not in err_500["detail"]
        assert "secretPass99" not in err_500["detail"]


async def test_two_phase_sse_interrupt_invalid_422_refresh_and_approve_resume(
    isolated_local_settings: Settings,
    tmp_path: Path,
) -> None:
    """验证两段式 SSE 主链路：首段中断收束 -> 刷新快照 -> 非法恢复 422 无损 -> 批准续流闭环。"""
    triage_m, tele_m, rb_m, plan_m = _build_payment_models(
        incident_id="INC-GW-001",
        planner_drafts=[
            {
                "action": "rollback_release",
                "params": {"target_version": "v2.18.3"},
                "risk_level": "high",
                "requires_execution": True,
                "rationale": "上线 v2.18.4 触发连接池耗尽，回滚稳定版本 v2.18.3。",
                "rollback_steps": ["若指标未收敛立即升级主值班人"],
            }
        ],
    )
    app = create_opspilot_app(
        settings=isolated_local_settings,
        embeddings=DeterministicEmbeddings(dimensions=64),
        reranker=LocalLexicalReranker(top_n=2),
        triage_model=triage_m,
        telemetry_model=tele_m,
        runbook_model=rb_m,
        planner_model=plan_m,
        data_dir=tmp_path / "gw-approve",
    )
    headers = {"X-API-Key": DEMO_API_KEY}
    async with _open_test_client(app) as client:
        # Phase 1: 发起流式排障 -> 到达 approval_gate 推送 interrupt 并优雅结束连接
        r1 = await client.post(
            "/api/v1/incidents/stream",
            headers=headers,
            json={
                "incident_id": "INC-GW-001",
                "service": "payment-gateway",
                "alert_summary": "payment-gateway 发布 v2.18.4 后报 ERR_PG_POOL_EXHAUSTED",
                "severity": "P0",
            },
        )
        assert r1.status_code == 200
        assert "text/event-stream" in r1.headers["content-type"]
        events1, comments1 = _parse_sse_wire(r1.text)
        assert "keepalive" in comments1
        event_names1 = [ev["event"] for ev in events1]
        assert event_names1[0] == "meta"
        assert "progress" in event_names1
        assert event_names1[-1] == "interrupt"
        interrupt_ev = events1[-1]["data"]
        thread_id = interrupt_ev["thread_id"]
        assert thread_id == "opspilot:INC-GW-001"
        assert interrupt_ev["plan"]["idempotency_key"] == "INC-GW-001:v1"
        assert interrupt_ev["editable_param_keys"] == ["target_version"]

        # 刷新恢复快照：确认停留在 awaiting_approval 且零副作用
        snap_resp = await client.get(f"/api/v1/incidents/{thread_id}", headers=headers)
        assert snap_resp.status_code == 200
        snap = snap_resp.json()
        assert snap["state"] == "awaiting_approval"
        assert snap["pending_interrupt"] is not None
        assert snap["execution_receipt"] is None
        assert snap["telemetry"]["health_status"] == "critical"

        # 非法恢复载荷（缺驳回理由 / 跨动作越界键 / 非白名单键）-> 422 且不污染检查点
        for bad_body in (
            {"action": "reject", "reviewer": "sre-lead", "reason": "  "},
            {
                "action": "edit",
                "reviewer": "sre-lead",
                "edited_params": {"shell_cmd": "whoami"},
            },
            {
                "action": "edit",
                "reviewer": "sre-lead",
                "edited_params": {"replicas": 8},
            },
        ):
            r_bad = await client.post(
                f"/api/v1/incidents/{thread_id}/resume",
                headers=headers,
                json=bad_body,
            )
            assert r_bad.status_code == 422
            assert r_bad.json()["error"] == "http_422"

        still_paused = await client.get(f"/api/v1/incidents/{thread_id}", headers=headers)
        assert still_paused.json()["state"] == "awaiting_approval"

        # Phase 2: 合法批准原线程续流（携带 Idempotency-Key）-> 双重幂等执行 -> 健康翻转
        r2 = await client.post(
            f"/api/v1/incidents/{thread_id}/resume",
            headers={**headers, "Idempotency-Key": "resume-idem-001"},
            json={
                "action": "approve",
                "reviewer": "sre-lead",
                "reason": "同意回滚至稳定版 v2.18.3",
            },
        )
        assert r2.status_code == 200
        assert r2.headers.get("X-Idempotent-Replay") == "false"
        assert "text/event-stream" in r2.headers["content-type"]
        events2, _ = _parse_sse_wire(r2.text)
        assert events2[-1]["event"] == "done"
        done_data = events2[-1]["data"]
        assert done_data["status"] == "resolved"
        assert done_data["execution_receipt"]["execution_count"] == 1
        assert done_data["execution_receipt"]["health_verification"]["before_status"] == "critical"
        assert done_data["execution_receipt"]["health_verification"]["after_status"] == "healthy"
        assert done_data["postmortem"]["memory_written"] is True

        # 同 Idempotency-Key 重放 /resume -> 直接重放历史 done 帧且返回 X-Idempotent-Replay: true
        r2_replay = await client.post(
            f"/api/v1/incidents/{thread_id}/resume",
            headers={**headers, "Idempotency-Key": "resume-idem-001"},
            json={
                "action": "approve",
                "reviewer": "sre-lead",
                "reason": "同意回滚至稳定版 v2.18.3",
            },
        )
        assert r2_replay.status_code == 200
        assert r2_replay.headers.get("X-Idempotent-Replay") == "true"
        events2_replay, _ = _parse_sse_wire(r2_replay.text)
        assert events2_replay[-1]["event"] == "done"
        assert events2_replay[-1]["data"]["execution_receipt"]["execution_count"] == 1

        # 已完成线程再次恢复 -> 409；不存在线程 -> 404
        r_again = await client.post(
            f"/api/v1/incidents/{thread_id}/resume",
            headers=headers,
            json={"action": "approve", "reviewer": "sre-lead", "reason": "重复提交"},
        )
        assert r_again.status_code == 409
        r_missing = await client.get("/api/v1/incidents/opspilot:NOT-EXIST", headers=headers)
        assert r_missing.status_code == 404


async def test_two_phase_sse_reject_replan_edit_and_ungrounded_direct_done(
    isolated_local_settings: Settings,
    tmp_path: Path,
) -> None:
    """验证驳回重规划多段续流 + 受控参数编辑，以及低置信只读升级无中断直达 done。"""
    # 1. replan-and-edit（offline=True 自动按剧本装配模型，验证多剧本无游标耗尽）
    app = create_opspilot_app(
        settings=isolated_local_settings,
        offline=True,
        data_dir=tmp_path / "gw-multi",
    )
    headers = {"X-API-Key": DEMO_API_KEY}
    async with _open_test_client(app) as client:
        r1 = await client.post(
            "/api/v1/incidents/stream",
            headers=headers,
            json={
                "incident_id": "INC-GW-EDIT",
                "service": "order-dispatch",
                "alert_summary": "order-dispatch 大促消费积压报 ERR_QUEUE_LAG_HIGH",
                "severity": "P1",
            },
        )
        assert r1.status_code == 200
        ev1, _ = _parse_sse_wire(r1.text)
        assert ev1[-1]["event"] == "interrupt"
        assert ev1[-1]["data"]["plan"]["plan_version"] == 1
        thread_edit = ev1[-1]["data"]["thread_id"]

        # 驳回 v1 -> 触发重规划 -> 再次停靠 v2 中断
        r2 = await client.post(
            f"/api/v1/incidents/{thread_edit}/resume",
            headers=headers,
            json={
                "action": "reject",
                "reviewer": "sre-lead",
                "reason": "首版步长过激，请收敛副本与灰度",
            },
        )
        assert r2.status_code == 200
        ev2, _ = _parse_sse_wire(r2.text)
        assert ev2[-1]["event"] == "interrupt"
        assert ev2[-1]["data"]["plan"]["plan_version"] == 2
        assert ev2[-1]["data"]["replan_count"] == 1

        # 受控 edit v2 -> 执行并翻转健康态
        r3 = await client.post(
            f"/api/v1/incidents/{thread_edit}/resume",
            headers=headers,
            json={
                "action": "edit",
                "reviewer": "sre-lead",
                "edited_params": {"replicas": 8, "canary_percent": 20},
                "reason": "收敛至 8 副本与 20% 灰度放行",
            },
        )
        assert r3.status_code == 200
        ev3, _ = _parse_sse_wire(r3.text)
        assert ev3[-1]["event"] == "done"
        done3 = ev3[-1]["data"]
        assert done3["status"] == "resolved"
        assert done3["execution_receipt"]["applied_params"] == {
            "replicas": 8,
            "canary_percent": 20,
        }
        assert done3["execution_receipt"]["health_verification"]["after_status"] == "healthy"

        # 2. 低置信只读升级（inventory-service）-> 跳过 interrupt 直达 done(escalated)
        r_esc = await client.post(
            "/api/v1/incidents/stream",
            headers=headers,
            json={
                "incident_id": "INC-GW-ESC",
                "service": "inventory-service",
                "alert_summary": "inventory-service 出现未知跨机房时钟漂移与证书错配告警",
                "severity": "P1",
            },
        )
        assert r_esc.status_code == 200
        ev_esc, _ = _parse_sse_wire(r_esc.text)
        assert not any(ev["event"] == "interrupt" for ev in ev_esc)
        assert ev_esc[-1]["event"] == "done"
        esc_data = ev_esc[-1]["data"]
        assert esc_data["status"] == "escalated"
        assert esc_data["execution_receipt"] is None
        assert esc_data["postmortem"]["memory_written"] is False


@pytest.mark.live
async def test_live_two_phase_sse_gateway_with_dashscope(tmp_path: Path) -> None:
    """真网冒烟：锁定本地存储，用真实阿里云百炼验证两段式 SSE 中断收束与批准续流全闭环。"""
    base_settings = get_settings()
    if base_settings.resolve_llm_api_key() is None and not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 DASHSCOPE_API_KEY / LLM_API_KEY，跳过真网网关冒烟测试。")

    local_only = base_settings.model_copy(
        update={
            "storage_backend_mode": "local",
            "storage_local_dir": tmp_path / "live-gw-data",
        }
    )
    app = create_opspilot_app(
        settings=local_only,
        offline=False,
        data_dir=tmp_path / "live-gw-store",
    )
    headers = {"X-API-Key": DEMO_API_KEY}
    async with _open_test_client(app) as client:
        r1 = await client.post(
            "/api/v1/incidents/stream",
            headers=headers,
            json={
                "incident_id": "INC-LIVE-GW-01",
                "service": "payment-gateway",
                "alert_summary": "payment-gateway 发布 v2.18.4 后报 ERR_PG_POOL_EXHAUSTED",
                "severity": "P0",
            },
        )
        assert r1.status_code == 200
        ev1, _ = _parse_sse_wire(r1.text)
        assert ev1[-1]["event"] == "interrupt"
        thread_id = ev1[-1]["data"]["thread_id"]

        snap = await client.get(f"/api/v1/incidents/{thread_id}", headers=headers)
        assert snap.status_code == 200
        assert snap.json()["state"] == "awaiting_approval"

        r2 = await client.post(
            f"/api/v1/incidents/{thread_id}/resume",
            headers=headers,
            json={
                "action": "approve",
                "reviewer": "live-gw-sre",
                "reason": "真网验收批准回滚",
            },
        )
        assert r2.status_code == 200
        ev2, _ = _parse_sse_wire(r2.text)
        assert ev2[-1]["event"] == "done"
        done_data = ev2[-1]["data"]
        assert done_data["status"] == "resolved"
        assert done_data["execution_receipt"]["health_verification"]["verified_healthy"] is True
        assert done_data["postmortem"]["memory_written"] is True
