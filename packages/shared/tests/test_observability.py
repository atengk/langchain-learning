"""双隔离观测上下文（Observability Context）测试。

默认全部离线确定性运行（隔离宿主机环境变量，通过 InMemorySpanExporter 断言双隔离
TracerProvider、敏感属性脱敏、跨中断确定性 trace_id 与 LangfuseResourceManager 缓存清理）；
真实 Phoenix OTLP HTTP 上报与 Langfuse auth_check 集成测试标记 @pytest.mark.live。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import http.server
import logging
import re
import socketserver
import threading
from typing import TypedDict

import pytest
import requests
from langchain_core.messages import AIMessage
from langfuse._client.resource_manager import LangfuseResourceManager
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import START, StateGraph
from langgraph.types import Command, interrupt
from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry import trace as otel_trace

from langchain_learning import (
    ObservabilityConfig,
    ObservabilitySession,
    ScriptedToolChatModel,
    Settings,
    get_settings,
    open_observability,
    resolve_observability_config,
)
from langchain_learning.redaction import REDACTED_SECRET

_OBS_ENV_VARS = (
    "PHOENIX_COLLECTOR_ENDPOINT",
    "LANGFUSE_BASE_URL",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGSMITH_TRACING",
    "LANGSMITH_API_KEY",
    "DASHSCOPE_API_KEY",
    "REDACT_EXTRA_SECRETS",
)


@pytest.fixture(autouse=True)
def isolated_observability_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """隔离宿主机可观测性相关环境变量（对 @pytest.mark.live 用例自动豁免）。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _OBS_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def test_resolve_observability_config_defaults_to_silent_disabled() -> None:
    """验证全空配置默认双后端关闭，保持零外发静默状态。"""
    cfg = Settings(_env_file=None)
    obs = resolve_observability_config(cfg)

    assert isinstance(obs, ObservabilityConfig)
    assert obs.phoenix_enabled is False
    assert obs.phoenix_endpoint is None
    assert obs.langfuse_enabled is False
    assert obs.langfuse_base_url is None


def test_resolve_observability_config_normalizes_phoenix_http_and_rejects_grpc_4317() -> None:
    """验证 Phoenix 仅填基础地址时自动补齐 /v1/traces，误填 gRPC :4317 时明确报错。"""
    base_only = Settings(_env_file=None, PHOENIX_COLLECTOR_ENDPOINT="http://127.0.0.1:6006")
    assert (
        resolve_observability_config(base_only).phoenix_endpoint
        == "http://127.0.0.1:6006/v1/traces"
    )

    with_slash = Settings(_env_file=None, PHOENIX_COLLECTOR_ENDPOINT="http://127.0.0.1:6006/")
    assert (
        resolve_observability_config(with_slash).phoenix_endpoint
        == "http://127.0.0.1:6006/v1/traces"
    )

    full_path = Settings(
        _env_file=None,
        PHOENIX_COLLECTOR_ENDPOINT="http://192.168.10.20:6006/v1/traces",
    )
    resolved_lan = resolve_observability_config(full_path)
    assert resolved_lan.phoenix_enabled is True
    assert resolved_lan.phoenix_endpoint == "http://192.168.10.20:6006/v1/traces"
    assert resolved_lan.phoenix_bypass_proxy is True

    sub_path = Settings(_env_file=None, PHOENIX_COLLECTOR_ENDPOINT="https://obs.example.com/px")
    resolved_pub = resolve_observability_config(sub_path)
    assert resolved_pub.phoenix_endpoint == "https://obs.example.com/px/v1/traces"
    assert resolved_pub.phoenix_bypass_proxy is False

    # 显式指定 bypass_proxy 可覆盖自动推导
    assert resolve_observability_config(sub_path, bypass_proxy=True).phoenix_bypass_proxy is True
    assert resolve_observability_config(full_path, bypass_proxy=False).phoenix_bypass_proxy is False

    for bad_grpc in (
        "http://127.0.0.1:4317",
        "http://192.168.10.20:4317/v1/traces",
    ):
        grpc_cfg = Settings(_env_file=None, PHOENIX_COLLECTOR_ENDPOINT=bad_grpc)
        with pytest.raises(ValueError, match="6006/v1/traces"):
            resolve_observability_config(grpc_cfg)

    bad_scheme = Settings(
        _env_file=None,
        PHOENIX_COLLECTOR_ENDPOINT="grpc://admin:mock-px-secret@203.0.113.55:6006",
    )
    with pytest.raises(ValueError, match="http") as bad_exc:
        resolve_observability_config(bad_scheme)
    assert "mock-px-secret" not in str(bad_exc.value)
    assert "203.0.113.55" not in str(bad_exc.value)


def test_resolve_observability_config_requires_complete_langfuse_settings() -> None:
    """验证自托管 Langfuse 需同时配置 base_url 与双密钥才启用，并保留 SecretStr 脱敏。"""
    partial = Settings(
        _env_file=None,
        LANGFUSE_BASE_URL="http://127.0.0.1:3000/",
        LANGFUSE_PUBLIC_KEY="mock-lf-pub-only",
    )
    assert resolve_observability_config(partial).langfuse_enabled is False

    complete = Settings(
        _env_file=None,
        LANGFUSE_BASE_URL="http://10.20.30.40:3000/",
        LANGFUSE_PUBLIC_KEY="mock-lf-pub-1234",
        LANGFUSE_SECRET_KEY="mock-lf-sec-5678",
    )
    obs = resolve_observability_config(complete)
    assert obs.langfuse_enabled is True
    assert obs.langfuse_base_url == "http://10.20.30.40:3000"
    assert obs.langfuse_bypass_proxy is True
    # 直接 repr/str 不应暴露明文密钥
    assert "mock-lf-sec-5678" not in repr(obs)
    assert "mock-lf-pub-1234" not in repr(obs)


def test_open_observability_silent_noop_when_unconfigured() -> None:
    """验证全空配置且未开启 capture_in_memory 时保持零外发、零全局副作用的静默状态。"""
    cfg = Settings(_env_file=None)
    with open_observability(settings=cfg) as session:
        assert isinstance(session, ObservabilitySession)
        assert session.openinference_enabled is False
        assert session.langfuse_enabled is False
        assert session.openinference_provider is None
        assert session.langfuse_provider is None
        assert session.langfuse_client is None
        assert session.get_openinference_spans() == ()
        assert session.get_langfuse_spans() == ()
        assert LangChainInstrumentor().is_instrumented_by_opentelemetry is False

        run_cfg = session.build_langchain_config(
            thread_id="silent-1",
            run_name="noop-check",
            tags=["offline"],
            metadata={"step": 1},
        )
        assert run_cfg["configurable"] == {"thread_id": "silent-1"}
        assert run_cfg["run_name"] == "noop-check"
        assert run_cfg["tags"] == ["offline"]
        assert run_cfg["metadata"] == {"step": 1}
        assert "callbacks" not in run_cfg


def test_open_observability_dual_isolated_providers_zero_cross_talk() -> None:
    """验证 capture_in_memory=True 下 OpenInference 与 Langfuse 使用独立 Provider 且零串扰。"""
    cfg = Settings(_env_file=None)
    global_provider = otel_trace.get_tracer_provider()

    with open_observability(settings=cfg, capture_in_memory=True) as session:
        assert session.openinference_enabled is True
        assert session.langfuse_enabled is True
        assert session.openinference_provider is not None
        assert session.langfuse_provider is not None
        assert session.openinference_provider is not session.langfuse_provider
        assert session.openinference_provider is not global_provider
        assert session.langfuse_provider is not global_provider

        model = ScriptedToolChatModel.from_messages([AIMessage(content="诊断通过")])
        reply = model.invoke(
            "检查订单服务状态",
            config=session.build_langchain_config(thread_id="iso-thread-1"),
        )
        assert reply.content == "诊断通过"

        oi_spans = session.get_openinference_spans()
        lf_spans = session.get_langfuse_spans()
        assert len(oi_spans) >= 1
        assert len(lf_spans) >= 1

        oi_scopes = {
            s.instrumentation_scope.name for s in oi_spans if s.instrumentation_scope is not None
        }
        lf_scopes = {
            s.instrumentation_scope.name for s in lf_spans if s.instrumentation_scope is not None
        }
        assert "openinference.instrumentation.langchain" in oi_scopes
        assert "langfuse-sdk" not in oi_scopes
        assert "langfuse-sdk" in lf_scopes
        assert "openinference.instrumentation.langchain" not in lf_scopes

    assert LangChainInstrumentor().is_instrumented_by_opentelemetry is False


def test_open_observability_redacts_sensitive_attributes_in_both_backends() -> None:
    """验证 OpenInference 与 Langfuse 双后端 Span 属性均经 redact_text 彻底脱敏。"""
    ds_secret = "mock-dashscope-secret-9999"
    extra_host = "internal-obs-host.corp"
    fake_api_key = "sk-" + "fake" * 5
    external_ip = "203.0.113.22"
    db_pass = "mock-db-pass-4321"
    cred_uri = f"postgresql://admin:{db_pass}@203.0.113.21:5432/prod"

    cfg = Settings(
        _env_file=None,
        DASHSCOPE_API_KEY=ds_secret,
        REDACT_EXTRA_SECRETS=extra_host,
    )
    sensitive_tokens = (ds_secret, extra_host, fake_api_key, external_ip, db_pass, "203.0.113.21")

    with open_observability(settings=cfg, capture_in_memory=True) as session:
        model = ScriptedToolChatModel.from_messages(
            [AIMessage(content=f"响应含 {ds_secret}、{fake_api_key} 与外部节点 {external_ip}")]
        )
        model.invoke(
            f"请检查 {cred_uri} 和内网主机 {extra_host}",
            config=session.build_langchain_config(
                thread_id="redact-thread-1",
                metadata={"token": ds_secret, "target_ip": external_ip},
            ),
        )

        oi_spans = session.get_openinference_spans()
        lf_spans = session.get_langfuse_spans()
        assert oi_spans and lf_spans

        for label, spans in (("openinference", oi_spans), ("langfuse", lf_spans)):
            serialized_attrs = "\n".join(
                f"{k}={v}" for span in spans for k, v in (span.attributes or {}).items()
            )
            assert REDACTED_SECRET in serialized_attrs, f"{label} 未检测到脱敏替换标记"
            for secret in sensitive_tokens:
                assert secret not in serialized_attrs, f"{label} Span 意外泄露敏感值：{secret}"

        # 验证异常事件（span.events）在 OpenInference 与 Langfuse 双侧同样完成脱敏
        session.clear_memory_spans()
        failing_model = ScriptedToolChatModel.from_messages(
            [RuntimeError(f"upstream failed with {ds_secret} at {external_ip}")]
        )
        with pytest.raises(RuntimeError):
            failing_model.invoke(
                "触发异常事件脱敏",
                config=session.build_langchain_config(thread_id="redact-err-1"),
            )
        for label, spans in (
            ("openinference", session.get_openinference_spans()),
            ("langfuse", session.get_langfuse_spans()),
        ):
            all_text = "\n".join(
                [f"{k}={v}" for s in spans for k, v in (s.attributes or {}).items()]
                + [
                    f"{ek}={ev}"
                    for s in spans
                    for evt in s.events
                    for ek, ev in (evt.attributes or {}).items()
                ]
            )
            assert ds_secret not in all_text, f"{label} 异常事件泄露密钥"
            assert external_ip not in all_text, f"{label} 异常事件泄露外部 IP"


def test_open_observability_cross_interrupt_deterministic_trace_id() -> None:
    """验证同一 thread_id 在 HITL 中断前与 Command(resume=...) 恢复后共享同一确定性 trace_id。"""

    class _AuditState(TypedDict):
        prompt: str
        decision: str
        result: str

    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(content="预检通过，待人工确认"),
            AIMessage(content="变更已签发上线"),
        ]
    )

    def _precheck(state: _AuditState) -> dict[str, str]:
        reply = model.invoke(state["prompt"])
        return {"result": str(reply.content)}

    def _approve(state: _AuditState) -> dict[str, str]:
        decision = interrupt({"summary": state["result"]})
        return {"decision": str(decision)}

    def _finalize(state: _AuditState) -> dict[str, str]:
        reply = model.invoke(f"审批结果：{state['decision']}")
        return {"result": str(reply.content)}

    graph = (
        StateGraph(_AuditState)
        .add_node("precheck", _precheck)
        .add_node("approve", _approve)
        .add_node("finalize", _finalize)
        .add_edge(START, "precheck")
        .add_edge("precheck", "approve")
        .add_edge("approve", "finalize")
        .compile(checkpointer=MemorySaver())
    )

    cfg = Settings(_env_file=None)
    with open_observability(settings=cfg, capture_in_memory=True) as session:
        tid_main = session.create_trace_id("ticket-hitl-42")
        tid_other = session.create_trace_id("ticket-other-99")
        assert re.fullmatch(r"[0-9a-f]{32}", tid_main)
        assert tid_main == session.create_trace_id("ticket-hitl-42")
        assert tid_main != tid_other

        # 第 1 轮：运行至 interrupt 暂停
        first = graph.invoke(
            {"prompt": "发布订单服务 v2.3", "decision": "", "result": ""},
            config=session.build_langchain_config(thread_id="ticket-hitl-42"),
        )
        assert "__interrupt__" in first
        first_spans = session.get_langfuse_spans()
        assert len(first_spans) >= 1
        first_tids = {format(s.context.trace_id, "032x") for s in first_spans}
        assert first_tids == {tid_main}

        # 第 2 轮：Command(resume=...) 恢复直至完成，必须与第 1 轮归入同一 trace_id
        session.clear_memory_spans()
        second = graph.invoke(
            Command(resume="approved"),
            config=session.build_langchain_config(thread_id="ticket-hitl-42"),
        )
        assert second["result"] == "变更已签发上线"
        second_spans = session.get_langfuse_spans()
        assert len(second_spans) >= 1
        second_tids = {format(s.context.trace_id, "032x") for s in second_spans}
        assert second_tids == {tid_main}

        with pytest.raises(ValueError, match="thread_id"):
            session.create_trace_id("   ")

        # configurable["thread_id"] 与 thread_id 冲突时立即报错；仅传 configurable 时对齐 trace_id
        with pytest.raises(ValueError, match="不一致"):
            session.build_langchain_config(
                thread_id="tid-a",
                configurable={"thread_id": "tid-b"},
            )
        cfg_only = session.build_langchain_config(configurable={"thread_id": "ticket-hitl-42"})
        assert cfg_only["configurable"]["thread_id"] == "ticket-hitl-42"
        assert cfg_only["metadata"]["langfuse_session_id"] == "ticket-hitl-42"
        assert len(cfg_only["callbacks"]) == 1
        assert cfg_only["callbacks"][0]._trace_context == {"trace_id": tid_main}


def test_open_observability_local_otlp_http_wire_export_and_redaction(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """离线本地 HTTP 接收器验证 Phoenix 与 Langfuse OTLP HTTP 实际线缆上报、鉴权头与脱敏。"""
    received: list[tuple[str, dict[str, str], bytes]] = []
    secret_val = "mock-wire-secret-7777"

    class _OtlpHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            received.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args: object) -> None:
            pass

    caplog.set_level(logging.ERROR, logger="opentelemetry")
    with socketserver.TCPServer(("127.0.0.1", 0), _OtlpHandler) as srv:
        port = srv.server_address[1]
        worker = threading.Thread(target=srv.serve_forever, daemon=True)
        worker.start()
        try:
            cfg = Settings(
                _env_file=None,
                DASHSCOPE_API_KEY=secret_val,
                PHOENIX_COLLECTOR_ENDPOINT=f"http://127.0.0.1:{port}",
                LANGFUSE_BASE_URL=f"http://127.0.0.1:{port}",
                LANGFUSE_PUBLIC_KEY="mock-wire-pk-001",
                LANGFUSE_SECRET_KEY="mock-wire-sk-001",
            )
            with open_observability(settings=cfg, service_name="wire-test") as session:
                model = ScriptedToolChatModel.from_messages(
                    [AIMessage(content=f"out:{secret_val}")]
                )
                model.invoke(
                    f"in:{secret_val}",
                    config=session.build_langchain_config(thread_id="wire-thread-1"),
                )
                session.flush()
        finally:
            srv.shutdown()

    paths = [path for path, _, _ in received]
    assert "/v1/traces" in paths
    assert "/api/public/otel/v1/traces" in paths
    for path, headers, body in received:
        assert secret_val.encode("utf-8") not in body
        if path == "/api/public/otel/v1/traces":
            assert headers.get("authorization", "").startswith("Basic ")
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_open_observability_reuses_same_public_key_across_sessions_and_cleans_on_error() -> None:
    """验证退出上下文清理 LangfuseResourceManager 缓存，同进程复用同一 public_key 零丢 Span。"""
    shared_pk = "mock-reuse-pk-001"
    cfg = Settings(
        _env_file=None,
        LANGFUSE_BASE_URL="http://127.0.0.1:3000",
        LANGFUSE_PUBLIC_KEY=shared_pk,
        LANGFUSE_SECRET_KEY="mock-reuse-sk-001",
    )

    for round_idx in (1, 2):
        with open_observability(
            settings=cfg,
            capture_in_memory=True,
            export_remote=False,
        ) as session:
            model = ScriptedToolChatModel.from_messages([AIMessage(content=f"ok-{round_idx}")])
            model.invoke(
                f"run-{round_idx}",
                config=session.build_langchain_config(thread_id=f"reuse-{round_idx}"),
            )
            assert len(session.get_openinference_spans()) >= 1
            assert len(session.get_langfuse_spans()) >= 1

        assert shared_pk not in LangfuseResourceManager._instances
        assert LangChainInstrumentor().is_instrumented_by_opentelemetry is False

    # 业务代码块抛异常时仍必须彻底清理资源并原样透传异常
    with (
        pytest.raises(RuntimeError, match="obs-biz-boom"),
        open_observability(settings=cfg, capture_in_memory=True, export_remote=False),
    ):
        raise RuntimeError("obs-biz-boom")

    assert shared_pk not in LangfuseResourceManager._instances
    assert LangChainInstrumentor().is_instrumented_by_opentelemetry is False


@pytest.mark.live
def test_live_langfuse_auth_check_and_otlp_http_export(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """真网验证自托管 Langfuse auth_check() 与 OTLP HTTP 上报零错误（按环境变量守卫）。"""
    cfg = get_settings()
    obs = resolve_observability_config(cfg)
    if not obs.langfuse_enabled:
        pytest.skip("未完整配置 LANGFUSE_BASE_URL / LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY。")

    # 仅启用 Langfuse，避免受 Phoenix 侧鉴权策略干扰
    lf_only_cfg = cfg.model_copy(update={"phoenix_collector_endpoint": None})
    caplog.set_level(logging.ERROR, logger="opentelemetry")
    with open_observability(
        settings=lf_only_cfg,
        service_name="lc-learn-shared-live-langfuse",
        capture_in_memory=True,
    ) as session:
        assert session.auth_check() is True
        model = ScriptedToolChatModel.from_messages(
            [AIMessage(content="shared langfuse live smoke ok")]
        )
        reply = model.invoke(
            "请确认 Langfuse OTLP HTTP 上报正常",
            config=session.build_langchain_config(
                thread_id="lc-learn-live-lf-smoke",
                run_name="shared-langfuse-live-smoke",
            ),
        )
        assert reply.content == "shared langfuse live smoke ok"
        session.flush()
        assert len(session.get_langfuse_spans()) >= 1

    otlp_errors = [
        rec.getMessage()
        for rec in caplog.records
        if rec.levelno >= logging.ERROR and "opentelemetry" in rec.name
    ]
    assert not otlp_errors, f"Langfuse OTLP HTTP 上报出现错误日志：{otlp_errors}"


@pytest.mark.live
def test_live_phoenix_otlp_http_export(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """真网验证 Arize Phoenix OTLP HTTP 上报（按 PHOENIX_COLLECTOR_ENDPOINT 守卫）。"""
    cfg = get_settings()
    obs = resolve_observability_config(cfg)
    if not obs.phoenix_enabled or obs.phoenix_endpoint is None:
        pytest.skip("未配置 PHOENIX_COLLECTOR_ENDPOINT 环境变量。")

    # 先验证 Phoenix 服务健康探针可达（绕过局域网系统代理）
    health_url = obs.phoenix_endpoint.removesuffix("/v1/traces") + "/healthz"
    with requests.Session() as sess:
        sess.trust_env = not obs.phoenix_bypass_proxy
        resp = sess.get(health_url, timeout=5.0)
        assert resp.status_code == 200

    # 仅启用 Phoenix，独立验证 OTLP HTTP 上报
    px_only_cfg = cfg.model_copy(
        update={
            "langfuse_base_url": None,
            "langfuse_public_key": None,
            "langfuse_secret_key": None,
        }
    )
    caplog.set_level(logging.ERROR, logger="opentelemetry")
    with open_observability(
        settings=px_only_cfg,
        service_name="lc-learn-shared-live-phoenix",
        capture_in_memory=True,
    ) as session:
        model = ScriptedToolChatModel.from_messages(
            [AIMessage(content="shared phoenix live smoke ok")]
        )
        reply = model.invoke(
            "请确认 Phoenix OTLP HTTP 上报正常",
            config=session.build_langchain_config(
                thread_id="lc-learn-live-px-smoke",
                run_name="shared-phoenix-live-smoke",
            ),
        )
        assert reply.content == "shared phoenix live smoke ok"
        session.flush()
        assert len(session.get_openinference_spans()) >= 1

    otlp_errors = [
        rec.getMessage()
        for rec in caplog.records
        if rec.levelno >= logging.ERROR and "opentelemetry" in rec.name
    ]
    if otlp_errors and all("401" in msg for msg in otlp_errors):
        pytest.skip(
            "目标 Phoenix 实例已启用 Bearer 鉴权（/healthz=200，无令牌 /v1/traces 返回 401）；"
            "如需端到端写入，请关闭 PHOENIX_ENABLE_AUTH 或配置 OTEL_EXPORTER_OTLP_HEADERS。"
        )
    assert not otlp_errors, f"Phoenix OTLP HTTP 上报出现错误日志：{otlp_errors}"
