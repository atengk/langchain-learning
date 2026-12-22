"""Lab 10 命令行实跑入口（lab-10-mcp-bridge）。

展示内置 `langchain[mcp]`（`MCPAdapter` + `MCPToolArtifact`）双传输聚合的两大核心场景：
1. `bridge`：本地 `stdio(Path)` 只读 SQLite 资产库 + 网络 `Streamable HTTP(/mcp)` 工单服务
   纯异步联动、结构化载荷提取、安全路径校验与 `MCPConfig` `<server>_` 命名空间前缀对照；
2. `error-resilience`：工单 MCP 工具业务错误（`isError=True`）转为 `ToolMessage(status="error")`
   后由异步 Agent 读懂错因并自愈重试成功。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Literal

from langchain_core._api import LangChainBetaWarning
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from lab_10_mcp_integration.bridge import arun_mcp_bridge
from lab_10_mcp_integration.schemas import MCPBridgeReport
from langchain_learning import redact_text


def _configure_stdio_utf8() -> None:
    """确保 Windows 管道与终端输出始终使用 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _quiet_runtime_noise() -> None:
    """静默 LangChainBetaWarning 与 FastMCP/Uvicorn 内部杂讯，确保终端实跑图整洁。"""
    warnings.filterwarnings("ignore", category=LangChainBetaWarning)
    warnings.filterwarnings("ignore", message="no workspace configured", category=UserWarning)
    for name in ("fastmcp", "mcp", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


def _format_payload_summary(audit_payload: object, fallback_text: str) -> str:
    """将 MCPToolArtifact["structured_content"] 格式化为紧凑单行 JSON 摘要。"""
    if isinstance(audit_payload, dict):
        # 优先提取核心结构化字段，避免在终端窄列里截断关键字段名
        priority_keys = (
            "ticket_id",
            "service_id",
            "tier",
            "slo_target",
            "p99_budget_ms",
            "severity",
            "assignee",
            "status",
            "count",
            "readonly_mode",
            "transport",
        )
        compact = {k: audit_payload[k] for k in priority_keys if k in audit_payload}
        if "contacts" in audit_payload and isinstance(audit_payload["contacts"], list):
            compact["contacts"] = [
                f"{c.get('role')}:{c.get('engineer_name')}({c.get('handle')})"
                for c in audit_payload["contacts"]
                if isinstance(c, dict)
            ]
        raw = json.dumps(compact or audit_payload, ensure_ascii=False, separators=(", ", ": "))
        return raw if len(raw) <= 200 else f"{raw[:197]}..."
    if audit_payload is not None:
        raw = json.dumps(audit_payload, ensure_ascii=False, separators=(", ", ": "))
        return raw if len(raw) <= 200 else f"{raw[:197]}..."
    text = " ".join(fallback_text.split())
    return text if len(text) <= 200 else f"{text[:197]}..."


def _render_report(console: Console, report: MCPBridgeReport) -> None:
    """以 Rich 面板与表格呈现安全校验、双传输命名空间对照、载荷审计与异步 Agent 终态。"""
    mode_badge = (
        "[bold green]双传输异步协同成功[/bold green]"
        if report.scenario == "bridge"
        else (
            "[bold green]协议错误拦截 → 自愈成功[/bold green]"
            if report.recovered_from_error
            else "[bold yellow]已捕获协议错误[/bold yellow]"
        )
    )
    guard_line = "已拦截（裸 str 路径 → ValueError）" if report.security_guard_message else "未检查"
    header = (
        f"[bold]运行场景：[/bold]{escape(report.scenario)}  "
        f"[bold]结果判定：[/bold]{mode_badge}\n"
        f"[bold]双传输通道：[/bold]stdio(Path只读SQLite) + "
        f"Streamable HTTP({escape(report.ticket_endpoint)})\n"
        f"[bold]路径安全红线：[/bold]{escape(guard_line)}"
    )
    console.print(
        Panel(
            header,
            title=escape("Lab 10 · 内置 langchain[mcp] 双传输异步桥接"),
            border_style="cyan",
        )
    )

    # 1. 双传输工具发现与 MCPConfig 前缀对照表（bridge 场景展示完整对照）
    if report.prefixed_config_tools:
        ns_table = Table(
            title="AsyncExitStack 单服聚合 vs MCPConfig 命名空间前缀隔离",
            show_lines=False,
            expand=True,
        )
        ns_table.add_column("聚合方式", width=26)
        ns_table.add_column("发现工具清单（纯异步 StructuredTool）", ratio=4, overflow="fold")
        ns_table.add_row(
            "[cyan]AsyncExitStack 双适配器[/cyan]",
            escape(", ".join(report.discovered_tools)),
        )
        ns_table.add_row(
            "[green]MCPConfig 多服务前缀[/green]",
            escape(", ".join(report.prefixed_config_tools)),
        )
        console.print(ns_table)

    # 2. 异步工具调用与 MCPToolArtifact["structured_content"] 审计表
    audit_table = Table(
        title=escape('异步 MCP 工具轨迹与 MCPToolArtifact["structured_content"] 审计'),
        show_lines=False,
        expand=True,
    )
    audit_table.add_column("步骤", justify="center", width=6)
    audit_table.add_column("工具名", width=24, overflow="fold")
    audit_table.add_column("状态", justify="center", width=8)
    audit_table.add_column("结构化载荷 / 错误反馈", ratio=4, overflow="fold")
    for idx, item in enumerate(report.tool_audits, start=1):
        status_cell = (
            "[bold green]SUCCESS[/bold green]"
            if item.status == "success"
            else "[bold red]ERROR[/bold red]"
        )
        summary = _format_payload_summary(item.structured_content, item.text_excerpt)
        audit_table.add_row(
            f"#{idx}",
            f"[cyan]{escape(item.tool_name)}[/cyan]",
            status_cell,
            escape(redact_text(summary)),
        )
    console.print(audit_table)

    # 3. 最终异步 Agent 响应面板
    console.print(
        Panel(
            escape(redact_text(report.final_answer)),
            title="异步 Agent 最终交付结论（ainvoke）",
            border_style="green",
        )
    )


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并运行 Lab 10 双传输 MCP 桥接实证。"""
    _configure_stdio_utf8()
    _quiet_runtime_noise()

    parser = argparse.ArgumentParser(
        prog="lab-10-mcp-bridge",
        description=(
            "Lab 10：内置 langchain[mcp] 与双传输 FastMCP（stdio + Streamable HTTP）异步桥接"
        ),
    )
    parser.add_argument(
        "--scenario",
        choices=("bridge", "error-resilience"),
        default="bridge",
        help="演示场景：bridge（双传输联动+载荷提取+前缀对照）或 error-resilience（工具错误自愈）",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="fast",
        help="对话模型档位（fast=qwen3.8-flash，smart=qwen4-max）",
    )
    parser.add_argument(
        "--task",
        default=None,
        help="可选自定义运维排障任务描述（覆盖默认场景任务）",
    )
    args = parser.parse_args(argv)

    scenario: Literal["bridge", "error-resilience"] = args.scenario
    tier: Literal["fast", "smart"] = args.tier
    console = Console(width=96)

    with tempfile.TemporaryDirectory(prefix="lab10_cli_") as tmp_dir:
        report = asyncio.run(
            arun_mcp_bridge(
                scenario=scenario,
                task=args.task,
                tier=tier,
                ticket_db_path=Path(tmp_dir) / "tickets.sqlite",
                inspect_config_prefix=(scenario == "bridge"),
            )
        )
    _render_report(console, report)


if __name__ == "__main__":
    main()
