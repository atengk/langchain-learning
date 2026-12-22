"""Lab 05 四通道原生流式排障的离线确定性测试与真网冒烟测试。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage

from lab_05_streaming_events import (
    StreamEventRecord,
    arun_stream_diagnosis,
    build_stream_diag_graph,
    run_stream_diagnosis,
)
from langchain_learning.config import get_settings
from langchain_learning.testing import ScriptedToolChatModel


def test_sync_incident_streams_all_four_channels_and_aggregates_tokens() -> None:
    """验证同步 stream 在 incident 场景下完整捕获 custom/tools/updates/messages 四通道事件。"""
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "scan_service_logs",
                        "args": {"service": "checkout-api"},
                        "id": "tc_logs",
                        "type": "tool_call",
                    },
                    {
                        "name": "inspect_slow_queries",
                        "args": {"service": "checkout-api"},
                        "id": "tc_sql",
                        "type": "tool_call",
                    },
                    {
                        "name": "fetch_pool_metrics",
                        "args": {"service": "checkout-api"},
                        "id": "tc_metrics",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(
                content=(
                    "根因定位：orders 表缺少联合索引引发慢查询，"
                    "拖垮数据库连接池（96/100），建议立即限流并补建索引。"
                )
            ),
        ],
        stream_chunk_size=8,
    )

    callback_events: list[StreamEventRecord] = []
    report = run_stream_diagnosis(
        scenario="incident",
        model=model,
        on_event=callback_events.append,
    )

    assert report.scenario == "incident"
    assert report.execution_mode == "sync"
    assert report.stats.custom_events >= 3
    assert report.stats.tool_started == 3
    assert report.stats.tool_output_deltas >= 5
    assert report.stats.tool_finished == 3
    assert report.stats.tool_errors == 0
    assert report.stats.update_events >= 4
    assert report.stats.message_chunks >= 4
    assert "orders 表缺少联合索引" in report.final_report
    assert len(callback_events) == len(report.events)

    custom_percents = [
        ev.payload["percent"]
        for ev in report.events
        if ev.channel == "custom" and "percent" in ev.payload
    ]
    assert custom_percents[0] < custom_percents[-1] == 100


def test_sync_tool_error_emits_tool_error_event_and_degrades_gracefully() -> None:
    """验证 tool-error 场景下 tools 通道准确发射 tool-error，且主图降级输出完整根因报告。"""
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "scan_service_logs",
                        "args": {"service": "checkout-api"},
                        "id": "tc_logs_err",
                        "type": "tool_call",
                    },
                    {
                        "name": "fetch_pool_metrics",
                        "args": {"service": "checkout-api"},
                        "id": "tc_metrics_err",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(
                content="降级根因结论：指标端点超时（504），基于应用日志确认连接池获取超时为主要瓶颈。"
            ),
        ],
        stream_chunk_size=8,
    )

    report = run_stream_diagnosis(scenario="tool-error", model=model)

    assert report.scenario == "tool-error"
    assert report.stats.tool_started == 2
    assert report.stats.tool_finished == 1
    assert report.stats.tool_errors == 1
    assert report.stats.tool_output_deltas >= 3
    assert report.stats.message_chunks >= 3
    assert "降级根因结论" in report.final_report

    error_events = [
        ev for ev in report.events if ev.channel == "tools" and ev.event_type == "tool-error"
    ]
    assert len(error_events) == 1
    assert "504" in error_events[0].summary


async def test_async_astream_captures_all_four_channels_and_tool_error() -> None:
    """验证异步 astream 链路同样完整捕获四通道事件与工具异常生命周期。"""
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "scan_service_logs",
                        "args": {"service": "checkout-api"},
                        "id": "tc_async_1",
                        "type": "tool_call",
                    },
                    {
                        "name": "fetch_pool_metrics",
                        "args": {"service": "checkout-api"},
                        "id": "tc_async_2",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(content="异步排障报告：已采集日志增量并在指标超时后完成降级诊断。"),
        ],
        stream_chunk_size=6,
    )

    report = await arun_stream_diagnosis(scenario="tool-error", model=model)

    assert report.execution_mode == "async"
    assert report.stats.custom_events >= 3
    assert report.stats.tool_started == 2
    assert report.stats.tool_output_deltas >= 3
    assert report.stats.tool_finished == 1
    assert report.stats.tool_errors == 1
    assert report.stats.update_events >= 4
    assert report.stats.message_chunks >= 4
    assert "异步排障报告" in report.final_report


def test_build_graph_exposes_expected_nodes_and_rejects_unknown_scenario() -> None:
    """验证图拓扑节点完整且未知场景立即抛出 ValueError。"""
    model = ScriptedToolChatModel.from_messages([])
    graph = build_stream_diag_graph(model=model)
    nodes = set(graph.get_graph().nodes)
    assert {"prepare_context", "diagnose_agent", "tools", "finalize_report"} <= nodes

    with pytest.raises(ValueError, match="未知"):
        run_stream_diagnosis(scenario="unknown", model=model)  # type: ignore[arg-type]


@pytest.mark.live
def test_live_dashscope_four_channel_streaming_smoke() -> None:
    """阿里云百炼 qwen3.8-flash 四通道真网流式排障冒烟测试（无密钥自动跳过）。"""
    settings = get_settings()
    if not settings.resolve_llm_api_key():
        pytest.skip("未配置 DASHSCOPE_API_KEY / LLM_API_KEY，跳过真网冒烟。")

    incident_report = run_stream_diagnosis(scenario="incident", tier="fast")
    assert incident_report.stats.custom_events >= 3
    assert incident_report.stats.tool_started >= 1
    assert incident_report.stats.tool_output_deltas >= 1
    assert incident_report.stats.tool_finished >= 1
    assert incident_report.stats.update_events >= 3
    assert incident_report.stats.message_chunks >= 2
    assert len(incident_report.final_report.strip()) >= 15

    err_report = run_stream_diagnosis(scenario="tool-error", tier="fast")
    assert err_report.stats.tool_errors >= 1
    assert len(err_report.final_report.strip()) >= 15
