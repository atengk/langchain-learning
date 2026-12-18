"""Lab 01 Rich 彩色终端实跑入口（lab-01-triage）。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Literal

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from lab_01_structured_agent.agent import classify_alert_lcel, run_triage
from langchain_learning.config import get_settings
from langchain_learning.redaction import redact_text

SCENARIO_PROMPTS: dict[str, str] = {
    "normal": "请立即分诊线上故障工单 INC-2026-0842，排查近期发布并确认责任团队与处置建议。",
    "recovery": (
        "请立即分诊值班群转发的工单 INC-2026-8420"
        "（告警摘要提到 payment-gateway 今天 08:15 的连接池告警），核实发布并给出处置建议。"
    ),
}


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _render_triage_report(
    scenario: str,
    tier: Literal["fast", "smart"],
    thinking: bool,
) -> None:
    settings = get_settings()
    console = _build_console()
    query = SCENARIO_PROMPTS[scenario]
    model_name = settings.llm_fast_model if tier == "fast" else settings.llm_smart_model

    console.print(
        f"[bold cyan]场景：[/bold cyan]{scenario}  "
        f"[bold cyan]模型档位：[/bold cyan]{tier} ({model_name}, thinking={thinking})"
    )
    console.print(f"[dim]输入请求：{redact_text(query, settings)}[/dim]\n")

    report = run_triage(query, tier=tier, thinking=thinking)

    trace_table = Table(
        title="工具调用与自恢复轨迹",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    trace_table.add_column("#", width=4, justify="right")
    trace_table.add_column("工具名称", style="bold magenta", width=22)
    trace_table.add_column("调用入参", style="white")
    trace_table.add_column("状态", width=10, justify="center")
    trace_table.add_column("返回摘要", style="dim")

    for idx, item in enumerate(report.tool_traces, start=1):
        status = "[bold green]OK[/bold green]" if item.ok else "[bold yellow]RETRY[/bold yellow]"
        args_str = redact_text(json.dumps(item.args, ensure_ascii=False), settings)
        trace_table.add_row(
            str(idx),
            item.tool_name,
            args_str,
            status,
            redact_text(item.summary, settings),
        )
    console.print(trace_table)
    console.print()

    pretty_json = redact_text(
        json.dumps(report.result.model_dump(), ensure_ascii=False, indent=2),
        settings,
    )
    console.print(
        Panel(
            f"[cyan]{pretty_json}[/cyan]",
            title="结构化分诊结论（TicketTriageResult）",
            box=box.SQUARE,
            border_style="green",
        )
    )


def main(argv: list[str] | None = None) -> None:
    """解析参数并运行 Lab 01 工单分诊或 LCEL 快筛演示。"""
    parser = argparse.ArgumentParser(
        prog="lab-01-triage",
        description="Lab 01：工单智能分诊与强契约工具调用 Agent 实跑入口",
    )
    parser.add_argument(
        "--scenario",
        choices=("normal", "recovery", "lcel"),
        default="normal",
        help="演示场景：normal（正常多工具分诊）、recovery（非法单号错误自恢复）、lcel（单步快筛）",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="fast",
        help="模型能力档位（fast 或 smart）",
    )
    parser.add_argument(
        "--thinking",
        action="store_true",
        help="在百炼端点上开启混合思考模式",
    )
    args = parser.parse_args(argv)

    if args.scenario == "lcel":
        settings = get_settings()
        console = _build_console()
        alert = "payment-gateway 出现 HikariPool 连接超时，P99 已飙升至 4.8 秒"
        tag = classify_alert_lcel(alert)
        pretty = redact_text(json.dumps(tag.model_dump(), ensure_ascii=False, indent=2), settings)
        console.print(
            Panel(
                f"[cyan]{pretty}[/cyan]",
                title="LCEL 单步快筛（AlertQuickTag）",
                border_style="blue",
            )
        )
        return

    _render_triage_report(args.scenario, args.tier, args.thinking)


if __name__ == "__main__":
    main()
