"""Lab 04 Rich 彩色终端实跑入口（lab-04-pr-review）。

支持 3 个内置仿真 PR 变更审查场景：
- `clean`：静态扫描无告警，条件边直通 `llm_reviewer` 并一次批准；
- `autofix`：命中 SQL 注入与缺超时规则，经 `security_auditor` -> `Command` 跳转 `auto_fixer`
  修复后回环复审通过，直观展示 Reducer 历史累加与条件边双分支切换；
- `circuit-break`：命中受限旧 SDK 裸 SQL 顽固红线，历经 `max_revisions` 轮修复后触发循环熔断，
  原子切换至 `escalate_pr` 升级人工安全审批。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import os
from typing import Literal

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from lab_04_stategraph_routing.fixtures import PR_SCENARIOS
from lab_04_stategraph_routing.graph import run_pr_review
from lab_04_stategraph_routing.schemas import PRReviewReport, ScenarioName
from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _severity_badge(severity: str) -> str:
    style_map = {
        "critical": "bold red",
        "high": "red",
        "medium": "yellow",
        "low": "cyan",
    }
    style = style_map.get(severity, "white")
    return f"[{style}]{severity.upper()}[/{style}]"


def _render_report(
    console: Console,
    settings: Settings,
    tier: str,
    report: PRReviewReport,
) -> None:
    model_name = settings.llm_fast_model if tier == "fast" else settings.llm_smart_model
    verdict_badge = (
        "[bold green]APPROVED（自动批准合并）[/bold green]"
        if report.verdict == "approved"
        else "[bold red]ESCALATED（升级人工审批）[/bold red]"
    )
    breaker_badge = (
        "[bold red]YES（触发循环熔断）[/bold red]" if report.circuit_broken else "[green]NO[/green]"
    )

    console.print(
        f"[bold cyan]PR 编号：[/bold cyan]{report.pr_id}  "
        f"[bold cyan]场景：[/bold cyan]{report.scenario}  "
        f"[bold cyan]模型：[/bold cyan]{model_name}  "
        f"[bold cyan]修复轮次：[/bold cyan]{report.revision_count}/{report.max_revisions}"
    )
    console.print(
        f"[bold cyan]PR 标题：[/bold cyan]{redact_text(report.pr_title, settings)}\n"
        f"[bold cyan]最终裁决：[/bold cyan]{verdict_badge}    "
        f"[bold cyan]循环熔断：[/bold cyan]{breaker_badge}\n"
    )

    # 1. 状态机节点流转与路由审计表（operator.add Reducer 轨迹）
    trail_table = Table(
        title="StateGraph 节点流转与路由审计轨迹（audit_log Reducer）",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    trail_table.add_column("步序", width=4, justify="right")
    trail_table.add_column("节点路由与状态变更记录", style="white", overflow="fold")

    for idx, entry in enumerate(report.audit_log, start=1):
        safe_entry = redact_text(entry, settings)
        if "熔断" in safe_entry or "escalate_pr" in safe_entry:
            styled = f"[bold red]{safe_entry}[/bold red]"
        elif "approve_pr" in safe_entry:
            styled = f"[bold green]{safe_entry}[/bold green]"
        elif "security_auditor" in safe_entry:
            styled = f"[yellow]{safe_entry}[/yellow]"
        elif "auto_fixer" in safe_entry:
            styled = f"[bold cyan]{safe_entry}[/bold cyan]"
        else:
            styled = safe_entry
        trail_table.add_row(str(idx), styled)
    console.print(trail_table)

    # 2. 跨轮次累计缺陷审计表（findings Reducer，对比剩余未解缺陷）
    console.print()
    findings_table = Table(
        title=(
            f"累计审查发现（findings Reducer 共 {len(report.total_findings)} 条，"
            f"终态剩余 {len(report.remaining_findings)} 条）"
        ),
        box=box.SQUARE,
        border_style="cyan",
        header_style="bold cyan",
        expand=True,
    )
    findings_table.add_column("轮次", width=4, justify="right")
    findings_table.add_column("规则", width=18, style="bold magenta", overflow="fold")
    findings_table.add_column("级别", width=8, justify="center")
    findings_table.add_column("来源节点", width=16, style="dim")
    findings_table.add_column("缺陷说明", style="white", overflow="fold")

    if not report.total_findings:
        findings_table.add_row("-", "[green]NONE[/green]", "-", "static_scanner", "全流程零告警")
    else:
        for finding in report.total_findings:
            findings_table.add_row(
                f"R{finding.round_index + 1}",
                finding.rule_id,
                _severity_badge(finding.severity),
                finding.source,
                redact_text(finding.summary, settings),
            )
    console.print(findings_table)

    # 3. 最终审查结论面板
    console.print()
    border = "green" if report.verdict == "approved" else "red"
    console.print(
        Panel(
            redact_text(report.final_summary, settings),
            title="最终审查裁决摘要",
            border_style=border,
            box=box.SQUARE,
        )
    )


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并运行自动化 PR 审查状态机。"""
    parser = argparse.ArgumentParser(
        prog="lab-04-pr-review",
        description="Lab 04：LangGraph StateGraph 自动化 PR 变更审查与分级修复终端演示",
    )
    parser.add_argument(
        "--scenario",
        choices=tuple(PR_SCENARIOS),
        default="autofix",
        help="内置 PR 审查演示场景（默认 autofix）",
    )
    parser.add_argument(
        "--max-revisions",
        type=int,
        default=2,
        help="自动修复最大允许轮次（默认 2）",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="fast",
        help="模型工厂能力档位（默认 fast）",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    console = _build_console()
    scenario: ScenarioName = args.scenario
    tier: Literal["fast", "smart"] = args.tier
    report = run_pr_review(
        scenario=scenario,
        max_revisions=args.max_revisions,
        tier=tier,
        settings=settings,
    )
    _render_report(console, settings, tier, report)


if __name__ == "__main__":
    main()
