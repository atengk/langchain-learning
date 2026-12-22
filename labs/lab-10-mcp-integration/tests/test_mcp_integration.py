"""Lab 10 内置 langchain[mcp] 与双传输 FastMCP 桥接双层测试。

覆盖全部核心验收路径：
1. 本地 stdio SQLite 资产库强制只读约束（uri=True, mode=ro + query_only=ON）；
2. 向 MCPAdapter 传入本地脚本裸字符串路径立即抛出 ValueError 安全拦截；
3. 真实 stdio(Path) + 真实回环随机端口 Streamable HTTP 双传输异步联动（查资产 -> 建工单）、
   纯异步工具校验、MCPToolArtifact["structured_content"] 载荷提取与 MCPConfig `<server>_` 前缀隔离；
4. 协议级错误容错：MCP ToolError 转为 status="error" 的 ToolMessage 后由 Agent 自愈重试成功；
5. @pytest.mark.live 阿里云百炼 qwen3.8-flash 真网双传输异步排障建单端到端冒烟。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import sqlite3
import warnings
from pathlib import Path

import pytest
from langchain_core._api import LangChainBetaWarning
from langchain_core.messages import AIMessage

from lab_10_mcp_integration import (
    CMDB_STDIO_SCRIPT,
    MCPBridgeReport,
    arun_mcp_bridge,
    build_mcp_config,
    init_demo_cmdb_db,
    open_mcp_bridge_tools,
    open_readonly_cmdb_connection,
    verify_bare_string_path_rejected,
)
from langchain_learning import ScriptedToolChatModel, get_settings

warnings.filterwarnings("ignore", category=LangChainBetaWarning)

_ENV_KEYS = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "EMBEDDING_API_KEY",
    "RERANK_API_KEY",
)


@pytest.fixture(autouse=True)
def isolated_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """离线测试隔离宿主机模型密钥；@pytest.mark.live 自动豁免。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_cmdb_sqlite_enforces_strict_readonly_mode(tmp_path: Path) -> None:
    """验证资产库初始化幂等且只读查询连接严格拒绝任何写操作。"""
    db_path = init_demo_cmdb_db(tmp_path / "cmdb.sqlite", overwrite=True)
    assert db_path.exists()

    with open_readonly_cmdb_connection(db_path) as conn:
        rows = conn.execute("SELECT service_id, tier FROM services ORDER BY service_id").fetchall()
        assert len(rows) >= 4
        assert any(r["service_id"] == "payment-gateway" for r in rows)

        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "UPDATE services SET owner_team = 'tampered' WHERE service_id = 'payment-gateway'"
            )


def test_bare_string_local_path_is_rejected_by_mcp_adapter() -> None:
    """安全红线：向 MCPAdapter 传入本地脚本裸字符串路径必须立即触发 ValueError。"""
    from langchain.mcp import MCPAdapter

    with pytest.raises(ValueError, match="URL|Path|MCPConfig"):
        MCPAdapter(str(CMDB_STDIO_SCRIPT))

    guard_msg = verify_bare_string_path_rejected(CMDB_STDIO_SCRIPT)
    assert "http" in guard_msg.lower() or "url" in guard_msg.lower()


async def test_path_target_stdio_and_streamable_http_tools_are_pure_async(tmp_path: Path) -> None:
    """验证直接传入 Path(...) 拉起本地 stdio 与随机端口 Streamable HTTP 产出纯异步工具。"""
    from langchain.mcp import MCPAdapter

    # 直接以裸 Path(...) 验证官方推荐的本地 stdio 传参契约（使用默认本地演示库）
    async with open_mcp_bridge_tools(ticket_db_path=tmp_path / "tickets_path.sqlite") as (
        tools,
        ticket_url,
    ):
        assert ticket_url.startswith("http://127.0.0.1:")
        assert ticket_url.endswith("/mcp")

        tool_names = {t.name for t in tools}
        assert {
            "get_service_profile",
            "list_oncall_contacts",
            "create_incident_ticket",
            "list_incident_tickets",
            "get_ticket_detail",
        }.issubset(tool_names)

        # 所有经 MCPAdapter 转换出的工具均为纯异步 StructuredTool（无同步 func）
        for tool in tools:
            assert getattr(tool, "coroutine", None) is not None
            assert getattr(tool, "func", None) is None

        # 验证 build_mcp_config + MCPAdapter(MCPConfig) 自动为多服务工具添加 <server>_ 前缀
        cfg = build_mcp_config(
            cmdb_script=CMDB_STDIO_SCRIPT,
            ticket_url=ticket_url,
        )
        async with MCPAdapter(cfg) as grouped_adapter:
            prefixed_names = {t.name for t in await grouped_adapter.list_tools()}
            assert "cmdb_get_service_profile" in prefixed_names
            assert "cmdb_list_oncall_contacts" in prefixed_names
            assert "tickets_create_incident_ticket" in prefixed_names


async def test_dual_transport_bridge_async_flow_and_structured_artifact(tmp_path: Path) -> None:
    """验证跨 stdio 资产库与 Streamable HTTP 工单库异步联动及 MCPToolArtifact 提取。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_profile",
                        "name": "get_service_profile",
                        "args": {"service_id": "payment-gateway"},
                        "type": "tool_call",
                    },
                    {
                        "id": "call_oncall",
                        "name": "list_oncall_contacts",
                        "args": {"service_id": "payment-gateway"},
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_create_ticket",
                        "name": "create_incident_ticket",
                        "args": {
                            "service_id": "payment-gateway",
                            "severity": "P0",
                            "title": "核心支付网关 P99 延迟突破 1800ms",
                            "assignee": "林致远 (@lin.zhiyuan)",
                            "summary": "核查 SLO 阈值 400ms 与上游依赖，按 P0 级建单通知主值班人。",
                        },
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content=(
                    "已完成 `payment-gateway` 资产核查并创建 P0 故障工单 INC-2026-0001，"
                    "指派给主值班人林致远（@lin.zhiyuan）。"
                )
            ),
        ]
    )

    report = await arun_mcp_bridge(
        scenario="bridge",
        model=fake_model,
        cmdb_db_path=tmp_path / "cmdb_bridge.sqlite",
        ticket_db_path=tmp_path / "tickets_bridge.sqlite",
        inspect_config_prefix=True,
    )

    assert isinstance(report, MCPBridgeReport)
    assert report.scenario == "bridge"
    assert report.recovered_from_error is False
    assert "cmdb_get_service_profile" in report.prefixed_config_tools
    assert "tickets_create_incident_ticket" in report.prefixed_config_tools

    by_name = {a.tool_name: a for a in report.tool_audits}
    assert set(by_name) == {
        "get_service_profile",
        "list_oncall_contacts",
        "create_incident_ticket",
    }
    assert all(a.status == "success" for a in report.tool_audits)

    # 校验 MCPToolArtifact["structured_content"] 真实还原了服务端结构化字典
    profile_payload = by_name["get_service_profile"].structured_content
    assert isinstance(profile_payload, dict)
    assert profile_payload["service_id"] == "payment-gateway"
    assert profile_payload["readonly_mode"] is True

    ticket_payload = by_name["create_incident_ticket"].structured_content
    assert isinstance(ticket_payload, dict)
    assert ticket_payload["ticket_id"].startswith("INC-")
    assert ticket_payload["severity"] == "P0"
    assert ticket_payload["transport"] == "streamable-http"


async def test_error_resilience_turns_mcp_error_into_tool_message_and_recovers(
    tmp_path: Path,
) -> None:
    """验证 MCP 工具业务报错转为 status='error' 的 ToolMessage，Agent 捕获后自愈重试成功。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            # 第 1 步：查值班人
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_oncall_err",
                        "name": "list_oncall_contacts",
                        "args": {"service_id": "order-dispatch"},
                        "type": "tool_call",
                    }
                ],
            ),
            # 第 2 步：刻意传入非法严重级别 CRITICAL 触发 MCP ToolError (isError=True)
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_bad_ticket",
                        "name": "create_incident_ticket",
                        "args": {
                            "service_id": "order-dispatch",
                            "severity": "CRITICAL",
                            "title": "订单调度消费积压告警",
                            "assignee": "陈思琪 (@chen.siqi)",
                            "summary": "首次尝试误填非标严重级别 CRITICAL。",
                        },
                        "type": "tool_call",
                    }
                ],
            ),
            # 第 3 步：Agent 读取 status="error" ToolMessage 后自动修正为标准级别 P1 重试
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_fixed_ticket",
                        "name": "create_incident_ticket",
                        "args": {
                            "service_id": "order-dispatch",
                            "severity": "P1",
                            "title": "订单调度消费积压告警",
                            "assignee": "陈思琪 (@chen.siqi)",
                            "summary": "收到工单服务级别校验错误后，自动修正为 P1 并成功提交。",
                        },
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content=(
                    "首次建单因级别 CRITICAL 被工单 MCP 服务拒绝（status=error），"
                    "已自动修正为标准 P1 级别并成功创建工单 INC-2026-0001。"
                )
            ),
        ]
    )

    report = await arun_mcp_bridge(
        scenario="error-resilience",
        model=fake_model,
        cmdb_db_path=tmp_path / "cmdb_err.sqlite",
        ticket_db_path=tmp_path / "tickets_err.sqlite",
        inspect_config_prefix=False,
    )

    assert report.recovered_from_error is True
    statuses = [(a.tool_name, a.status) for a in report.tool_audits]
    assert ("create_incident_ticket", "error") in statuses
    assert ("create_incident_ticket", "success") in statuses

    error_audit = next(a for a in report.tool_audits if a.status == "error")
    assert "P0/P1/P2/P3" in error_audit.text_excerpt

    ok_ticket_audit = next(
        a
        for a in report.tool_audits
        if a.tool_name == "create_incident_ticket" and a.status == "success"
    )
    assert ok_ticket_audit.structured_content["severity"] == "P1"
    assert ok_ticket_audit.structured_content["ticket_id"].startswith("INC-")


@pytest.mark.live
async def test_live_dashscope_dual_transport_mcp_bridge(tmp_path: Path) -> None:
    """真网验证阿里云百炼 qwen3.8-flash 驱动真实双传输异步 MCP 排障建单与错误自愈。"""
    cfg = get_settings()
    if not cfg.resolve_llm_api_key():
        pytest.skip("需要配置 DASHSCOPE_API_KEY 或 LLM_API_KEY 运行真网冒烟测试。")

    bridge_report = await arun_mcp_bridge(
        scenario="bridge",
        tier="fast",
        settings=cfg,
        cmdb_db_path=tmp_path / "live_cmdb.sqlite",
        ticket_db_path=tmp_path / "live_tickets.sqlite",
        inspect_config_prefix=True,
    )
    tool_names_called = {a.tool_name for a in bridge_report.tool_audits if a.status == "success"}
    assert "get_service_profile" in tool_names_called
    assert "create_incident_ticket" in tool_names_called
    assert any(
        isinstance(a.structured_content, dict) and "ticket_id" in a.structured_content
        for a in bridge_report.tool_audits
    )

    err_report = await arun_mcp_bridge(
        scenario="error-resilience",
        tier="fast",
        settings=cfg,
        cmdb_db_path=tmp_path / "live_cmdb_err.sqlite",
        ticket_db_path=tmp_path / "live_tickets_err.sqlite",
        inspect_config_prefix=False,
    )
    assert err_report.recovered_from_error is True
    assert any(a.status == "error" for a in err_report.tool_audits)
    assert any(
        a.tool_name == "create_incident_ticket" and a.status == "success"
        for a in err_report.tool_audits
    )
