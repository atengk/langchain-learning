"""Lab 13 Rich 彩色终端实跑入口（lab-13-deep-agent）。

在隔离虚拟沙箱工作区中运行 `deepagents 0.7+` 多文件需求分析与设计文档生成全链路，
清晰呈现规划清单、Skills 渐进加载、大输出自动落盘与回读、只读权限隔离、双子代理协同
（声明式 `SubAgent` + LangGraph `CompiledSubAgent`）及产出文档章节结构。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from lab_13_deep_agents.agent import run_deep_spec_workflow
from lab_13_deep_agents.schemas import DeepSpecReport, ModelTier
from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _safe_workspace_label(workspace_dir: str) -> str:
    """仅展示隔离沙箱的末级目录名与虚拟根路径，避免在截图中暴露宿主机绝对路径。"""
    leaf = Path(workspace_dir).name or "sandbox"
    return f"sandbox://{leaf}/"


def _render_report(
    console: Console,
    settings: Settings,
    main_model_name: str,
    analyst_model_name: str,
    report: DeepSpecReport,
) -> None:
    ws_label = escape(redact_text(_safe_workspace_label(report.workspace_dir), settings))
    safe_main = escape(redact_text(main_model_name, settings))
    safe_analyst = escape(redact_text(analyst_model_name, settings))
    console.print(
        f"[bold cyan]沙箱工作区：[/bold cyan]{ws_label}  "
        f"[bold cyan]主代理：[/bold cyan]{safe_main}  "
        f"[bold cyan]盘点子代理：[/bold cyan]{safe_analyst}\n"
    )

    mech_table = Table(
        title="Deep Agents 0.7 五大核心机制与双子代理实证核验",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    mech_table.add_column("机制模块", width=24, style="bold magenta")
    mech_table.add_column("状态", width=10)
    mech_table.add_column("运行实证细节", style="white", overflow="fold")

    def _badge(ok: bool, yes: str = "PASS", no: str = "MISS") -> str:
        return f"[bold green]{yes}[/bold green]" if ok else f"[bold red]{no}[/bold red]"

    todo_done = sum(1 for item in report.todos if item.status == "completed")
    todo_detail = (
        f"共 {len(report.todos)} 项规划（已完成 {todo_done}/{len(report.todos)}）"
        if report.todos
        else "未记录 Todo 条目"
    )
    evict_detail = (
        f"自动驱逐 {len(report.evicted_files)} 个文件（{', '.join(report.evicted_files[:2])}），"
        f"分段回读={'YES' if report.evicted_reread else 'NO'}"
        if report.evicted_files
        else "未触发大输出落盘"
    )
    sub_detail = (
        f"已调用：{', '.join(report.subagents_invoked)}"
        if report.subagents_invoked
        else "未检测到子代理调用"
    )
    audit = report.audit_result
    audit_detail = (
        f"得分 {audit.score}/100 | 命中 {len(audit.present_sections)}/5 章节 | "
        f"缺失基线 {len(audit.missing_guardrails)} 项"
        if audit is not None
        else "无审查回执"
    )

    both_subagents_ok = {"requirements_analyst", "design_compliance_auditor"}.issubset(
        set(report.subagents_invoked)
    )
    mech_table.add_row(
        "1. TodoList (opt-in)",
        _badge(bool(report.todos)),
        escape(redact_text(todo_detail, settings)),
    )
    mech_table.add_row(
        "2. Skills 渐进披露",
        _badge(report.skill_loaded),
        "按需 read_file 加载 /skills/tech-spec-writer/SKILL.md 写作规范",
    )
    mech_table.add_row(
        "3. 大输出自动落盘",
        _badge(bool(report.evicted_files)),
        escape(redact_text(evict_detail, settings)),
    )
    mech_table.add_row(
        "4. 沙箱权限隔离",
        _badge(report.permission_denied_verified),
        "deny write /inputs/** & /skills/**，无 Shell execute，只读种子 0 篡改",
    )
    mech_table.add_row(
        "5. 双子代理协同",
        _badge(both_subagents_ok),
        escape(redact_text(sub_detail, settings)),
    )
    mech_table.add_row(
        "6. CompiledSubAgent 审查",
        _badge(audit is not None and audit.passed),
        escape(redact_text(audit_detail, settings)),
    )
    console.print(mech_table)

    console.print()
    spec_table = Table(
        title=f"交付产物预览：{report.output_spec_path}（{report.spec_char_count} 字符）",
        box=box.SQUARE,
        border_style="green",
        header_style="bold green",
        expand=True,
    )
    spec_table.add_column("#", width=4, justify="right", style="bold cyan")
    spec_table.add_column("产出章节结构（由确定性子图核验）", style="white", overflow="fold")
    for idx, heading in enumerate(report.spec_headings[:8], start=1):
        spec_table.add_row(str(idx), escape(redact_text(heading, settings)))
    if not report.spec_headings:
        spec_table.add_row("-", "[red]未检测到二级标题[/red]")
    console.print(spec_table)

    console.print()
    summary_text = (
        audit.summary if audit is not None else f"工作流已结束，产物存在={report.spec_exists}。"
    )
    console.print(
        Panel(
            escape(redact_text(summary_text, settings)),
            title="深度智能体交付结论",
            border_style="green" if (audit and audit.passed) else "yellow",
            box=box.SQUARE,
        )
    )


def main(argv: list[str] | None = None) -> None:
    """CLI 主入口。"""
    parser = argparse.ArgumentParser(
        prog="lab-13-deep-agent",
        description="Lab 13：Deep Agents 0.7 多文件需求分析与设计文档生成实证",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="可选沙箱输出目录（缺省自动在系统临时目录复制工作区种子，绝不污染仓库）",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="smart",
        help="主代理模型档位（默认 smart，盘点子代理固定使用 fast）",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    main_tier: ModelTier = args.tier
    analyst_tier: ModelTier = "fast"
    main_model_name = settings.llm_smart_model if main_tier == "smart" else settings.llm_fast_model
    analyst_model_name = settings.llm_fast_model
    console = _build_console()

    report = run_deep_spec_workflow(
        workspace_dir=args.workspace,
        main_tier=main_tier,
        analyst_tier=analyst_tier,
        settings=settings,
    )
    _render_report(console, settings, main_model_name, analyst_model_name, report)


if __name__ == "__main__":
    main()
