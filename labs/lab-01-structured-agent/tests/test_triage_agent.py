"""Lab 01 离线确定性单测与阿里云百炼真网冒烟测试。

默认运行 `uv run pytest` 仅执行 100% 离线确定性测试；
显式运行 `uv run pytest -m live` 触发阿里云百炼真网端到端验证。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import json

import pytest
from langchain_core.messages import AIMessage

from lab_01_structured_agent.agent import classify_alert_lcel, run_triage
from lab_01_structured_agent.schemas import AlertQuickTag, TicketTriageResult
from lab_01_structured_agent.tools import lookup_ticket
from langchain_learning.config import get_settings
from langchain_learning.models import get_embeddings, get_reranker
from langchain_learning.testing import ScriptedToolChatModel


# region offline-tests
def test_normal_triage_calls_multiple_tools_and_returns_structured_result() -> None:
    """离线验证多步工具调用与 TicketTriageResult 结构化输出闭环。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_1",
                        "name": "lookup_ticket",
                        "args": {"ticket_id": "INC-2026-0842"},
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_2",
                        "name": "check_recent_release",
                        "args": {"service_name": "payment-gateway"},
                    },
                    {
                        "id": "call_3",
                        "name": "get_service_owner",
                        "args": {"service_name": "payment-gateway"},
                    },
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_4",
                        "name": "TicketTriageResult",
                        "args": {
                            "ticket_id": "INC-2026-0842",
                            "service_name": "payment-gateway",
                            "severity": "P1",
                            "category": "release/connection-pool",
                            "root_cause_summary": "v2.4.1 将数据库连接池上限误调低至 10 引发超时",
                            "recommended_action": "回滚 payment-gateway 至 v2.4.0 并复测 P99",
                            "owner_team": "核心交易与支付平台组",
                            "requires_human_approval": True,
                            "evidence_sources": [
                                "lookup_ticket(INC-2026-0842)",
                                "check_recent_release(payment-gateway)",
                                "get_service_owner(payment-gateway)",
                            ],
                        },
                    }
                ],
            ),
        ]
    )

    report = run_triage("请分诊工单 INC-2026-0842", model=fake_model)

    assert isinstance(report.result, TicketTriageResult)
    assert report.result.ticket_id == "INC-2026-0842"
    assert report.result.severity == "P1"
    assert report.result.requires_human_approval is True
    assert [t.tool_name for t in report.tool_traces] == [
        "lookup_ticket",
        "check_recent_release",
        "get_service_owner",
    ]
    assert all(t.ok for t in report.tool_traces)
    assert len(fake_model.invocations) == 3


def test_tool_error_recovery_corrects_invalid_ticket_id() -> None:
    """离线验证非法工单号返回结构化错误线索后，Agent 自动纠错并完成分诊。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_bad",
                        "name": "lookup_ticket",
                        "args": {"ticket_id": "BAD-0842"},
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_fix",
                        "name": "lookup_ticket",
                        "args": {"ticket_id": "INC-2026-0842"},
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_rel",
                        "name": "check_recent_release",
                        "args": {"service_name": "payment-gateway"},
                    },
                    {
                        "id": "call_own",
                        "name": "get_service_owner",
                        "args": {"service_name": "payment-gateway"},
                    },
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_done",
                        "name": "TicketTriageResult",
                        "args": {
                            "ticket_id": "INC-2026-0842",
                            "service_name": "payment-gateway",
                            "severity": "P1",
                            "category": "release/connection-pool",
                            "root_cause_summary": "修正单号后确认 v2.4.1 连接池配置缩容导致超时",
                            "recommended_action": "提交审批后回滚至 v2.4.0",
                            "owner_team": "核心交易与支付平台组",
                            "requires_human_approval": True,
                            "evidence_sources": ["lookup_ticket(INC-2026-0842)"],
                        },
                    }
                ],
            ),
        ]
    )

    report = run_triage("帮我查工单 BAD-0842", model=fake_model)

    assert report.tool_traces[0].tool_name == "lookup_ticket"
    assert report.tool_traces[0].ok is False
    assert "INVALID_TICKET_FORMAT" in report.tool_traces[0].summary
    assert report.tool_traces[1].ok is True
    assert report.result.ticket_id == "INC-2026-0842"


# endregion offline-tests


def test_lookup_ticket_contract_returns_recoverable_hints() -> None:
    """验证工具在非法格式与不存在工单号下均返回结构化纠错线索而非抛异常。"""
    bad = json.loads(lookup_ticket.invoke({"ticket_id": "BAD-0842"}))
    assert bad["ok"] is False
    assert bad["error_code"] == "INVALID_TICKET_FORMAT"
    assert "INC-2026-0842" in bad["active_tickets"]

    missing = json.loads(lookup_ticket.invoke({"ticket_id": "INC-2026-9999"}))
    assert missing["ok"] is False
    assert missing["error_code"] == "TICKET_NOT_FOUND"


def test_lcel_quick_classification_offline() -> None:
    """离线验证 LCEL 单步轻量结构化提取管道。"""
    expected = AlertQuickTag(
        service_hint="payment-gateway",
        urgency="high",
        summary="支付网关连接池耗尽导致高延迟",
    )
    fake_model = ScriptedToolChatModel.from_messages([], structured_responses=[expected])
    tag = classify_alert_lcel("payment-gateway 连接超时", model=fake_model)

    assert tag == expected


@pytest.mark.live
def test_live_dashscope_normal_triage() -> None:
    """真网冒烟：使用阿里云百炼跑通多工具工单分诊与结构化输出。"""
    settings = get_settings()
    if not settings.resolve_llm_api_key():
        pytest.skip("未配置真实模型密钥，跳过 live 测试。")

    report = run_triage(
        "请分诊线上故障工单 INC-2026-0842，核实近期发布与责任团队并输出处置建议。",
        tier="fast",
    )
    assert report.result.ticket_id == "INC-2026-0842"
    assert report.result.service_name == "payment-gateway"
    assert report.result.requires_human_approval is True
    called_names = {t.tool_name for t in report.tool_traces}
    assert {"lookup_ticket", "check_recent_release", "get_service_owner"}.issubset(called_names)


@pytest.mark.live
def test_live_dashscope_error_recovery() -> None:
    """真网冒烟：验证百炼模型收到工具错误线索后自主修正工单号。"""
    settings = get_settings()
    if not settings.resolve_llm_api_key():
        pytest.skip("未配置真实模型密钥，跳过 live 测试。")

    report = run_triage(
        "群里把单号误写为 BAD-0842，帮我核实正确单号并完成分诊。",
        tier="fast",
    )
    assert report.result.ticket_id == "INC-2026-0842"
    assert any(not t.ok for t in report.tool_traces)
    assert any(t.ok and t.tool_name == "lookup_ticket" for t in report.tool_traces)


@pytest.mark.live
def test_live_dashscope_embeddings_and_reranker() -> None:
    """真网冒烟：验证百炼 text-embedding-v4 与自封装 gte-rerank-v2 端到端可用。"""
    from langchain_core.documents import Document

    settings = get_settings()
    if not settings.resolve_llm_api_key():
        pytest.skip("未配置真实模型密钥，跳过 live 测试。")

    emb = get_embeddings(settings=settings)
    vec = emb.embed_query("支付网关连接池耗尽")
    assert len(vec) == settings.embedding_dimensions

    reranker = get_reranker(top_n=2, settings=settings)
    docs = [
        Document(page_content="前端暗黑主题配色规范说明"),
        Document(page_content="payment-gateway 发布 v2.4.1 后连接池缩容回滚 Runbook"),
        Document(page_content="日常工单响应 SLA 汇总表"),
    ]
    ranked = reranker.compress_documents(docs, query="支付网关连接池回滚")
    assert len(ranked) == 2
    assert "payment-gateway" in ranked[0].page_content
    assert ranked[0].metadata["rerank_backend"] == f"dashscope:{settings.rerank_model}"
