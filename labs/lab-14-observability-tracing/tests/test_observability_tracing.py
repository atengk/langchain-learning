"""Lab 14 可观测慢节点诊断、跨中断单 Trace 串联与离线 OTel Span 断言测试。

默认全部离线确定性运行（通过 monkeypatch 隔离宿主机环境变量，使用 ScriptedToolChatModel、
本地内存/临时 SQLite 检查点与 open_observability(capture_in_memory=True)）；
真实阿里云百炼与外部可观测平台联调测试标记 @pytest.mark.live。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langgraph.types import Command

from lab_14_observability_tracing import (
    ReleaseChangeRequest,
    TraceDiagnosisReport,
    analyze_captured_spans,
    build_release_audit_graph,
    run_observability_diagnosis,
)
from lab_14_observability_tracing.cli import main as cli_main
from langchain_learning import (
    ScriptedToolChatModel,
    Settings,
    get_settings,
    open_checkpointer,
    open_observability,
    resolve_observability_config,
)
from langchain_learning.redaction import REDACTED_SECRET

_ENV_VARS = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "STORAGE_BACKEND_MODE",
    "STORAGE_LOCAL_DIR",
    "POSTGRES_URI",
    "PHOENIX_COLLECTOR_ENDPOINT",
    "LANGFUSE_BASE_URL",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGSMITH_TRACING",
    "LANGSMITH_API_KEY",
    "REDACT_EXTRA_SECRETS",
)


@pytest.fixture(autouse=True)
def isolated_lab14_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """隔离宿主机环境变量（对 @pytest.mark.live 用例自动豁免）。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def test_release_audit_graph_slow_tool_retry_and_hitl_approval_flow(tmp_path: Path) -> None:
    """验证 3 工具巡检、受控瞬态重试、慢节点画像与原生 interrupt 审批恢复闭环。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=(
                    "预检结论：manifest 正常，DDL 锁表耗时偏高，金丝雀重试后健康，"
                    "建议审批后低峰发布。"
                )
            ),
            AIMessage(content="发布签发完成：checkout-api v2.14.0 已按低峰窗口放行上线。"),
        ]
    )
    req = ReleaseChangeRequest(
        service="checkout-api",
        version="v2.14.0",
        change_summary="新增订单分表索引并升级连接池参数",
    )

    with open_checkpointer(settings=settings, db_path=":memory:") as cp:
        graph, tracker = build_release_audit_graph(
            model=model,
            checkpointer=cp,
            slow_delay_ms=25.0,
            canary_fail_times=1,
        )
        cfg = {"configurable": {"thread_id": "lab14-unit-approve"}}

        # 第 1 轮：执行全部巡检工具并停在审批 interrupt 节点
        paused = graph.invoke(
            {
                "service": req.service,
                "version": req.version,
                "change_summary": req.change_summary,
                "operator": req.operator,
            },
            config=cfg,
        )
        assert "__interrupt__" in paused
        assert paused["manifest_report"]["checksum_ok"] is True
        assert paused["migration_profile"]["measured_ms"] >= 20.0
        assert paused["canary_probe"]["healthy"] is True
        assert paused["canary_probe"]["attempt"] == 2
        assert tracker.canary_attempts == 2
        assert tracker.canary_retries == 1

        # 第 2 轮：人工批准恢复并完成最终签发
        final = graph.invoke(
            Command(
                resume={
                    "action": "approve",
                    "reviewer": "sre-lead",
                    "note": "已在维护窗口加锁保护，批准上线",
                }
            ),
            config=cfg,
        )
        assert "__interrupt__" not in final
        assert final["release_status"] == "released"
        assert "checkout-api" in final["release_bulletin"]
        assert len(model.invocations) == 2


def test_release_audit_graph_hitl_reject_skips_release_signoff(tmp_path: Path) -> None:
    """验证人工驳回审批时直接终止图流转，不执行下游签发节点与二次模型调用。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(content="预检结论：DDL 锁表风险偏高，请人工评估。"),
            AIMessage(content="不应被调用的签发节点"),
        ]
    )

    with open_checkpointer(settings=settings, db_path=":memory:") as cp:
        graph, _ = build_release_audit_graph(
            model=model,
            checkpointer=cp,
            slow_delay_ms=5.0,
        )
        cfg = {"configurable": {"thread_id": "lab14-unit-reject"}}

        paused = graph.invoke(
            {
                "service": "payment-core",
                "version": "v4.2.0",
                "change_summary": "大表字段变更",
                "operator": "sre-oncall",
            },
            config=cfg,
        )
        assert "__interrupt__" in paused

        rejected = graph.invoke(
            Command(
                resume={
                    "action": "reject",
                    "reviewer": "dba-oncall",
                    "note": "DDL 锁表窗口风险过高，延后至凌晨执行",
                }
            ),
            config=cfg,
        )
        assert rejected["release_status"] == "rejected"
        assert "延后至凌晨" in rejected["release_bulletin"]
        assert len(model.invocations) == 1


def test_run_observability_diagnosis_captures_span_tree_slow_node_and_unified_trace(
    tmp_path: Path,
) -> None:
    """离线断言 OpenInference Span 父子层级、慢工具归因与 Langfuse 跨中断确定性 trace_id。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(content="预检发现 DDL 锁表耗时最高，金丝雀已重试恢复，建议低峰发布。"),
            AIMessage(content="checkout-api v2.14.0 已签发上线。"),
        ]
    )
    req = ReleaseChangeRequest(
        service="checkout-api",
        version="v2.14.0",
        change_summary="新增订单分表索引并收紧连接池超时",
    )

    with open_observability(
        settings=settings,
        service_name="lab14-offline-test",
        capture_in_memory=True,
        export_remote=False,
    ) as session:
        report = run_observability_diagnosis(
            req,
            model=model,
            settings=settings,
            session=session,
            thread_id="lab14-unified-thread-42",
            slow_delay_ms=40.0,
            canary_fail_times=1,
            export_remote=False,
        )

        assert isinstance(report, TraceDiagnosisReport)
        assert report.status == "released"
        assert report.thread_id == "lab14-unified-thread-42"
        assert report.canary_attempts == 2
        assert report.canary_retries == 1
        assert report.openinference_span_count >= 5
        assert report.langfuse_span_count >= 2

        # 验证捕获到完整的父子 Span 层级与慢工具归因
        assert any(entry.has_parent for entry in report.span_timings)
        assert report.slowest_tool_name == "profile_db_migration_lock"
        assert report.top_slow_nodes
        assert any(
            entry.name == "profile_db_migration_lock" and entry.duration_ms >= 30.0
            for entry in report.top_slow_nodes
        )

        # 验证跨中断两轮分离执行共享完全一致的 32 位十六进制确定性 trace_id
        expected_tid = session.create_trace_id("lab14-unified-thread-42")
        assert re.fullmatch(r"[0-9a-f]{32}", report.langfuse_trace_id)
        assert report.langfuse_trace_id == expected_tid
        assert report.round1_langfuse_trace_ids == [expected_tid]
        assert report.round2_langfuse_trace_ids == [expected_tid]
        assert report.cross_interrupt_trace_unified is True
        assert report.redaction_verified is True


def test_run_observability_diagnosis_redacts_probe_secrets_across_both_backends(
    tmp_path: Path,
) -> None:
    """验证人为注入的模拟密钥、凭据 URI 与外部 IP 在双后端导出 Span 中零泄露。"""
    probe_secret = "mock-lab14-secret-9999"
    fake_api_key = "sk-" + "lab14" * 4
    external_ip = "203.0.113.44"
    cred_uri = "postgresql://ops:mock-pg-pass-88@203.0.113.45:5432/audit"

    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=tmp_path,
        REDACT_EXTRA_SECRETS=probe_secret,
    )
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(content=f"预检完成（引用 {probe_secret} 与 {external_ip} 已脱敏处理）"),
            AIMessage(content=f"发布签发完成（密钥 {fake_api_key} 不应外泄）"),
        ]
    )
    req = ReleaseChangeRequest(
        service="billing-api",
        version="v3.1.0",
        change_summary=f"核验 {cred_uri} 迁移窗口（令牌 {probe_secret}）",
    )

    with open_observability(
        settings=settings,
        service_name="lab14-redaction-test",
        capture_in_memory=True,
        export_remote=False,
    ) as session:
        report = run_observability_diagnosis(
            req,
            model=model,
            settings=settings,
            session=session,
            thread_id="lab14-redact-thread-1",
            slow_delay_ms=10.0,
            export_remote=False,
            probe_secrets=(probe_secret, fake_api_key, external_ip, "mock-pg-pass-88"),
        )
        assert report.redaction_verified is True

        oi_spans = session.get_openinference_spans()
        lf_spans = session.get_langfuse_spans()
        assert oi_spans and lf_spans
        for label, spans in (("openinference", oi_spans), ("langfuse", lf_spans)):
            blob = "\n".join(
                [f"{k}={v}" for s in spans for k, v in (s.attributes or {}).items()]
                + [
                    f"{ek}={ev}"
                    for s in spans
                    for evt in s.events
                    for ek, ev in (evt.attributes or {}).items()
                ]
            )
            assert REDACTED_SECRET in blob, f"{label} 未出现脱敏替换标记"
            for secret in (
                probe_secret,
                fake_api_key,
                external_ip,
                "mock-pg-pass-88",
                "203.0.113.45",
            ):
                assert secret not in blob, f"{label} Span 泄露敏感值：{secret}"


def test_cli_offline_assert_scenario_prints_redacted_scorecard(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """验证 lab-14-trace --scenario offline-assert 离线通过、默认唯一 thread_id 且零泄密。"""
    # 零 Span 时脱敏核验不得空真放行
    _, _, _, empty_ok = analyze_captured_spans([], [], secrets_to_verify=["mock-secret-9999"])
    assert empty_ok is False

    assert cli_main(["--scenario", "offline-assert", "--slow-ms", "15"]) == 0
    out1 = capsys.readouterr().out
    assert "profile_db_migration_lock" in out1
    assert "UNIFIED" in out1
    assert "mock-probe-secret-9999" not in out1

    assert cli_main(["--scenario", "offline-assert", "--slow-ms", "15"]) == 0
    out2 = capsys.readouterr().out
    tid_re = re.compile(r"(lab14-checkout-api-[0-9a-f]{8})")
    m1, m2 = tid_re.search(out1), tid_re.search(out2)
    assert m1 is not None and m2 is not None
    assert m1.group(1) != m2.group(1)


@pytest.mark.live
def test_live_bailian_release_audit_and_observability_export(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """真网验证阿里云百炼实跑 Lab 14 全流程并上报已配置的 Phoenix / Langfuse。"""
    cfg = get_settings()
    if not cfg.resolve_llm_api_key():
        pytest.skip("未配置阿里云百炼或 OpenAI 兼容模型密钥，跳过真网冒烟测试。")

    obs_cfg = resolve_observability_config(cfg)
    req = ReleaseChangeRequest(
        service="checkout-api",
        version="v2.14.0",
        change_summary="新增订单分表索引并收紧连接池等待超时至 2s",
    )

    caplog.set_level(logging.ERROR, logger="opentelemetry")
    report = run_observability_diagnosis(
        req,
        tier="fast",
        settings=cfg,
        db_path=tmp_path / "live_lab14.sqlite",
        thread_id="lab14-live-smoke-01",
        slow_delay_ms=120.0,
        canary_fail_times=1,
        capture_in_memory=True,
        export_remote=True,
    )

    assert report.status == "released"
    assert report.canary_attempts == 2
    assert report.canary_retries == 1
    assert report.slowest_tool_name == "profile_db_migration_lock"
    assert report.cross_interrupt_trace_unified is True
    assert report.redaction_verified is True
    assert report.audit_summary
    assert report.release_bulletin

    # 若配置了 Langfuse，验证无非 401（Phoenix 鉴权）类 OTLP 上报错误
    if obs_cfg.langfuse_enabled:
        non_auth_errors = [
            rec.getMessage()
            for rec in caplog.records
            if rec.levelno >= logging.ERROR
            and "opentelemetry" in rec.name
            and "401" not in rec.getMessage()
        ]
        assert not non_auth_errors, f"真网 OTLP 上报出现异常：{non_auth_errors}"
