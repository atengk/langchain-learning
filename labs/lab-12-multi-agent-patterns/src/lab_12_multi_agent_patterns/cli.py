"""Lab 12 Rich 彩色终端实跑入口（lab-12-multi-agent）。

在同一份《订单服务拆库与异步事件总线迁移方案》上顺序运行一种或全部四种官方协作拓扑
（`subagents`、`handoffs`、`send`、`subgraphs`），输出结构化横向对比面板与审计轨迹。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import os

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from lab_12_multi_agent_patterns.comparison import run_topology_comparison
from lab_12_multi_agent_patterns.schemas import (
    ModelTier,
    TopologyChoice,
    TopologyComparisonReport,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text

_TOPOLOGY_LABELS: dict[str, str] = {
    "subagents": "1. Subagents-as-Tools",
    "handoffs": "2. Handoffs (移交)",
    "send": "3. Router + Send",
    "subgraphs": "4. Subgraphs (隔离)",
}


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _render_report(
    console: Console,
    settings: Settings,
    model_name: str,
    topology: TopologyChoice,
    report: TopologyComparisonReport,
) -> None:
    proposal = report.proposal
    console.print(
        f"[bold cyan]评审方案：[/bold cyan]{proposal.proposal_id} · {escape(proposal.title)}\n"
        f"[bold cyan]拓扑范围：[/bold cyan]{topology}  "
        f"[bold cyan]风险标签：[/bold cyan]{', '.join(proposal.risk_tags)}  "
        f"[bold cyan]模型：[/bold cyan]{model_name}\n"
    )

    compare_table = Table(
        title="四大官方多智能体协作拓扑同输入横向对比（原生 LangChain 1.7 + LangGraph 1.3）",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    compare_table.add_column("协作拓扑", width=21, style="bold magenta", overflow="fold")
    compare_table.add_column("控制权流向", style="white", overflow="fold")
    compare_table.add_column("调用", width=5, justify="right")
    compare_table.add_column("并发", width=5, justify="right")
    compare_table.add_column("私有隔离", width=9)
    compare_table.add_column("总分/裁决", width=16)

    decision_colors = {
        "approve": "green",
        "approve_with_conditions": "yellow",
        "reject": "red",
    }
    decision_short = {
        "approve": "approve",
        "approve_with_conditions": "cond_pass",
        "reject": "reject",
    }

    for verdict in report.verdicts:
        m = verdict.metrics
        iso_text = (
            "[bold green]0 泄漏[/bold green]"
            if m.private_state_isolated
            else "[yellow]共享对话[/yellow]"
        )
        color = decision_colors.get(verdict.decision, "white")
        short_dec = decision_short.get(verdict.decision, verdict.decision)
        score_text = f"[{color}]{verdict.overall_score} · {short_dec}[/{color}]"
        compare_table.add_row(
            _TOPOLOGY_LABELS.get(verdict.topology, verdict.topology),
            escape(m.control_flow),
            str(m.model_calls),
            f"{m.parallel_branches}x",
            iso_text,
            score_text,
        )
    console.print(compare_table)

    console.print()
    trace_table = Table(
        title="各拓扑执行轨迹与子图隔离核验实证",
        box=box.SQUARE,
        border_style="green",
        header_style="bold green",
        expand=True,
    )
    trace_table.add_column("拓扑", width=11, style="bold cyan")
    trace_table.add_column(
        "关键轨迹（工具委派 / 控制权移交 / Send 扇出 / 子图投影）", overflow="fold"
    )

    for verdict in report.verdicts:
        compact_items = [
            f"{entry[:44]}…" if len(entry) > 45 else entry
            for entry in verdict.handoff_or_route_trace[:4]
        ]
        joined_trace = " | ".join(compact_items) or "-"
        trace_table.add_row(
            verdict.topology,
            escape(redact_text(joined_trace, settings)),
        )
    console.print(trace_table)

    if len(report.verdicts) == 1:
        summary_text = report.verdicts[0].summary
    else:
        by_topo = {v.topology: v for v in report.verdicts}
        parts = [f"共完成 {len(report.verdicts)} 种官方拓扑同输入收敛对比"]
        if "send" in by_topo:
            parts.append(f"Router + Send 实测 {by_topo['send'].metrics.parallel_branches}x 并行")
        if "subgraphs" in by_topo:
            leaked_cnt = len(by_topo["subgraphs"].metrics.private_keys_leaked)
            parts.append(f"Subgraphs 父图终态私有键泄漏 {leaked_cnt} 项")
        if "handoffs" in by_topo:
            parts.append(
                f"Handoffs 历经 {len(by_topo['handoffs'].handoff_or_route_trace)} 步控制权移交"
            )
        summary_text = "；".join(parts) + "。"
    console.print()
    console.print(
        Panel(
            escape(redact_text(summary_text, settings)),
            title="工程选型实证摘要",
            border_style="green",
            box=box.SQUARE,
        )
    )


def main(argv: list[str] | None = None) -> None:
    """CLI 主入口。"""
    parser = argparse.ArgumentParser(
        prog="lab-12-multi-agent",
        description="Lab 12：四大官方多智能体协作拓扑与子图隔离横向实证",
    )
    parser.add_argument(
        "--topology",
        choices=("all", "subagents", "handoffs", "send", "subgraphs"),
        default="all",
        help="选择运行全部四拓扑横向对比（默认 all）或单一拓扑",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="fast",
        help="模型档位（默认 fast）",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    tier: ModelTier = args.tier
    topology: TopologyChoice = args.topology
    model_name = settings.llm_fast_model if tier == "fast" else settings.llm_smart_model
    console = _build_console()

    report = run_topology_comparison(
        topology=topology,
        tier=tier,
        settings=settings,
    )
    _render_report(console, settings, model_name, topology, report)


if __name__ == "__main__":
    main()
