"""Lab 10 内置 langchain[mcp] 双传输安全聚合、异步 Agent 编排与载荷审计。

严格基于 LangChain 1.7 主包内置 `from langchain.mcp import MCPAdapter, MCPToolArtifact`：
- 本地 `stdio` 只读资产库必须通过 `Path(...)`、显式传输对象或 `MCPConfig` 拉起
  （裸字符串触发安全校验拒绝）；
- 网络 `Streamable HTTP` 工单服务经 `http://127.0.0.1:<port>/mcp` 接入；
- 全链路仅以异步 `await adapter.list_tools()` 与 `await agent.ainvoke(...)` 驱动，
  提取 `ToolMessage.artifact["structured_content"]` 与 `status="error"` 容错自愈轨迹。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import sys
import warnings
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastmcp.client.transports import PythonStdioTransport
from fastmcp.mcp_config import MCPConfig
from langchain.agents import create_agent
from langchain_core._api import LangChainBetaWarning
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import BaseTool

from lab_10_mcp_integration.cmdb_stdio_server import CMDB_STDIO_SCRIPT, init_demo_cmdb_db
from lab_10_mcp_integration.schemas import MCPBridgeReport, ToolCallAudit
from lab_10_mcp_integration.ticket_http_server import run_ticket_http_server
from langchain_learning import Settings, get_chat_model, get_settings

# `langchain.mcp` 处于官方 beta 命名空间，导入期显式控制告警避免污染终端实跑输出
with warnings.catch_warnings():
    warnings.simplefilter("ignore", LangChainBetaWarning)
    from langchain.mcp import MCPAdapter, MCPToolArtifact

SCENARIO_TASKS: dict[Literal["bridge", "error-resilience"], str] = {
    "bridge": (
        "核心支付网关 payment-gateway 刚刚触发 P99 延迟 1850ms 告警。"
        "请先调用资产库工具查询该服务的 SLO 画像与值班联系人，随后通过工单服务"
        "创建一条指派给主值班人的 P0 故障工单，并在最终答复中汇总 SLO 阈值、值班人与工单编号。"
    ),
    "error-resilience": (
        "订单调度服务 order-dispatch 发生消费积压，请先查询其值班联系人；"
        "随后先按上游告警原始非标严重级别 'CRITICAL' 调用 create_incident_ticket 建单"
        "（验证服务端校验拦截）；若工具返回错误消息，请根据错误提示自动修正为合规严重级别 'P1' "
        "再次建单并指派给主值班人，最后总结错误自愈过程与最终工单编号。"
    ),
}

_SYSTEM_PROMPT = (
    "你是生产应急 SRE 协同助手，通过双传输 MCP 工具桥接本地只读服务资产库与网络故障工单中心。\n"
    "工作准则：\n"
    "1. 建单前必须先调用资产库工具核查服务画像或值班联系人，严禁编造值班人与 SLO 指标；\n"
    "2. 若某个 MCP 工具返回错误（status=error），仔细阅读报错说明并修正参数后重试，"
    "绝不隐瞒失败或凭空编造工单编号；\n"
    "3. 最终使用纯文本中文条目简洁汇报核查结果、处理动作与真实工单编号"
    "（不要使用 Emoji 表情或 Markdown 表格）。"
)


# region mcp-config-namespace
def verify_bare_string_path_rejected(script_path: Path = CMDB_STDIO_SCRIPT) -> str:
    """实证 MCPAdapter 安全边界：传入本地脚本裸字符串路径时立即抛出 ValueError。"""
    bare_path = str(script_path.resolve())
    try:
        MCPAdapter(bare_path)
    except ValueError as exc:
        return str(exc)
    raise AssertionError(f"预期 MCPAdapter 拒绝裸字符串本地路径，但未抛出 ValueError：{bare_path}")


def build_mcp_config(
    *,
    ticket_url: str,
    cmdb_script: Path = CMDB_STDIO_SCRIPT,
    cmdb_db_path: Path | None = None,
) -> MCPConfig:
    """构造声明式多服务 MCPConfig，驱动 MCPAdapter 自动附加 `<server>_` 命名空间前缀防重名。"""
    stdio_args = [str(cmdb_script.resolve())]
    if cmdb_db_path is not None:
        stdio_args.extend(["--db-path", str(cmdb_db_path.resolve())])

    return MCPConfig.from_dict(
        {
            "mcpServers": {
                "cmdb": {
                    "command": sys.executable,
                    "args": stdio_args,
                    "transport": "stdio",
                },
                "tickets": {
                    "url": ticket_url,
                    "transport": "http",
                },
            }
        }
    )


# endregion mcp-config-namespace


def _stringify_tool_content(content: Any) -> str:
    """将 ToolMessage 文本块列表或字符串归一化为易读中文摘要。"""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and "text" in block:
                parts.append(str(block["text"]))
            else:
                parts.append(str(block))
        return "\n".join(p.strip() for p in parts if p.strip())
    return str(content).strip()


# region mcp-adapter-bridge
@asynccontextmanager
async def open_mcp_bridge_tools(
    *,
    cmdb_script: Path = CMDB_STDIO_SCRIPT,
    cmdb_db_path: Path | None = None,
    ticket_url: str | None = None,
    ticket_db_path: Path | None = None,
) -> AsyncIterator[tuple[list[BaseTool], str]]:
    """在 AsyncExitStack 下连接本地 stdio 只读库与 Streamable HTTP 工单服务并聚合纯异步工具。"""
    init_demo_cmdb_db(cmdb_db_path)

    async with AsyncExitStack() as stack:
        if ticket_url is None:
            active_ticket_url = await stack.enter_async_context(
                run_ticket_http_server(db_path=ticket_db_path)
            )
        else:
            active_ticket_url = ticket_url

        # 默认直接传 Path(...) 走官方推荐安全路径协议；指定隔离临时库时显式传 --db-path 参数
        if cmdb_db_path is None:
            cmdb_target: Path | PythonStdioTransport = Path(cmdb_script).resolve()
        else:
            cmdb_target = PythonStdioTransport(
                script_path=Path(cmdb_script).resolve(),
                args=["--db-path", str(cmdb_db_path.resolve())],
            )

        cmdb_adapter = await stack.enter_async_context(MCPAdapter(cmdb_target))
        ticket_adapter = await stack.enter_async_context(MCPAdapter(active_ticket_url))

        cmdb_tools = await cmdb_adapter.list_tools()
        ticket_tools = await ticket_adapter.list_tools()
        yield ([*cmdb_tools, *ticket_tools], active_ticket_url)


def build_mcp_bridge_agent(
    tools: Sequence[BaseTool],
    *,
    model: BaseChatModel | None = None,
    tier: Literal["fast", "smart"] = "fast",
    settings: Settings | None = None,
) -> Any:
    """使用 LangChain 1.7 create_agent 绑定双传输纯异步 MCP 工具。"""
    cfg = settings or get_settings()
    active_model = model or get_chat_model(tier=tier, settings=cfg)
    return create_agent(
        model=active_model,
        tools=list(tools),
        system_prompt=_SYSTEM_PROMPT,
    )


def extract_tool_audits(messages: Sequence[BaseMessage]) -> list[ToolCallAudit]:
    """从消息轨迹提取工具调用状态与 ToolMessage.artifact 中的 MCPToolArtifact 结构化载荷。"""
    call_args_by_id: dict[str, dict[str, Any]] = {}
    for msg in messages:
        if isinstance(msg, AIMessage):
            for tc in msg.tool_calls or []:
                tc_id = str(tc.get("id") or "")
                if tc_id:
                    raw_args = tc.get("args")
                    call_args_by_id[tc_id] = dict(raw_args) if isinstance(raw_args, dict) else {}

    audits: list[ToolCallAudit] = []
    for msg in messages:
        if not isinstance(msg, ToolMessage):
            continue
        structured_payload: Any = None
        artifact: MCPToolArtifact | Any = getattr(msg, "artifact", None)
        if isinstance(artifact, dict) and "structured_content" in artifact:
            structured_payload = artifact["structured_content"]
        status: Literal["success", "error"] = "error" if msg.status == "error" else "success"
        audits.append(
            ToolCallAudit(
                call_id=str(msg.tool_call_id or ""),
                tool_name=str(msg.name or "unknown_tool"),
                status=status,
                arguments=call_args_by_id.get(str(msg.tool_call_id or ""), {}),
                text_excerpt=_stringify_tool_content(msg.content),
                structured_content=structured_payload,
            )
        )
    return audits


async def arun_mcp_bridge(
    *,
    scenario: Literal["bridge", "error-resilience"] = "bridge",
    task: str | None = None,
    tier: Literal["fast", "smart"] = "fast",
    settings: Settings | None = None,
    model: BaseChatModel | None = None,
    cmdb_db_path: Path | None = None,
    ticket_db_path: Path | None = None,
    inspect_config_prefix: bool = True,
) -> MCPBridgeReport:
    """一键纯异步执行 Lab 10 双传输 MCP 工具聚合、结构化载荷提取与容错自愈验证。"""
    active_task = (task or SCENARIO_TASKS[scenario]).strip()
    if not active_task:
        raise ValueError("task 不能为空。")

    guard_msg = verify_bare_string_path_rejected(CMDB_STDIO_SCRIPT)

    async with open_mcp_bridge_tools(
        cmdb_script=CMDB_STDIO_SCRIPT,
        cmdb_db_path=cmdb_db_path,
        ticket_db_path=ticket_db_path,
    ) as (tools, ticket_url):
        discovered_names = [t.name for t in tools]
        prefixed_names: list[str] = []
        if inspect_config_prefix:
            mcp_cfg = build_mcp_config(
                ticket_url=ticket_url,
                cmdb_script=CMDB_STDIO_SCRIPT,
                cmdb_db_path=cmdb_db_path,
            )
            async with MCPAdapter(mcp_cfg) as grouped_adapter:
                prefixed_names = [t.name for t in await grouped_adapter.list_tools()]

        agent = build_mcp_bridge_agent(tools, model=model, tier=tier, settings=settings)
        # MCPAdapter 产出的工具为纯异步 StructuredTool，全链路必须使用 ainvoke/astream
        result = await agent.ainvoke({"messages": [{"role": "user", "content": active_task}]})
        messages: list[BaseMessage] = list(result.get("messages", []))
        audits = extract_tool_audits(messages)

        final_answer = ""
        for msg in reversed(messages):
            if isinstance(msg, AIMessage) and msg.content:
                final_answer = _stringify_tool_content(msg.content)
                if final_answer:
                    break

        recovered_from_error = any(
            later.tool_name == err.tool_name and later.status == "success"
            for idx, err in enumerate(audits)
            if err.status == "error"
            for later in audits[idx + 1 :]
        )

        return MCPBridgeReport(
            scenario=scenario,
            task=active_task,
            ticket_endpoint=ticket_url,
            discovered_tools=discovered_names,
            prefixed_config_tools=prefixed_names,
            security_guard_message=guard_msg,
            tool_audits=audits,
            recovered_from_error=recovered_from_error,
            final_answer=final_answer,
        )


# endregion mcp-adapter-bridge
