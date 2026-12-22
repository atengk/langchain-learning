"""Lab 06 Rich 彩色终端实跑入口（lab-06-time-travel）。

支持 3 个递进实证场景：
- `crash-resume`：实证 `durability="sync"` 硬崩溃后精准断点续跑 vs
  `durability="exit"` 丢检查点重跑；
- `time-travel`：展示 `get_state_history()` 时间线、`update_state(..., as_node="validate_rules")`
  历史分叉重放，以及“原分支 vs 分叉分支”结果对照表；
- `functional-compare`：演练 Functional API（`@entrypoint` + `@task`）中途故障续跑命中任务缓存，
  并输出与 `StateGraph` 的工程选型速查对照。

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

from lab_06_checkpoints_time_travel.functional import run_functional_compare_demo
from lab_06_checkpoints_time_travel.graph import (
    run_crash_resume_demo,
    run_time_travel_demo,
)
from lab_06_checkpoints_time_travel.schemas import (
    CrashResumeReport,
    FunctionalCompareReport,
    ModelTier,
    ScenarioName,
    TimeTravelReport,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _short_cp(cp_id: str | None) -> str:
    """提取 UUIDv6 检查点 ID 中唯一定序变化的第 2–3 段（9 字符），避免同毫秒前缀撞车。"""
    if not cp_id:
        return "-"
    parts = cp_id.split("-")
    if len(parts) >= 3:
        return f"{parts[1]}-{parts[2]}"
    return cp_id[:10]


def _render_crash_resume(
    console: Console,
    settings: Settings,
    model_name: str,
    report: CrashResumeReport,
) -> None:
    console.print(
        f"[bold cyan]巡检任务：[/bold cyan]{report.job_id}  "
        f"[bold cyan]场景：[/bold cyan]crash-resume  "
        f"[bold cyan]存储后端：[/bold cyan]{report.storage_backend}  "
        f"[bold cyan]模型：[/bold cyan]{model_name}\n"
    )

    table = Table(
        title="Durability 持久化策略实证对照（Worker 模拟 OOM Kill 退出码 137）",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    table.add_column("模式", width=8, style="bold magenta")
    table.add_column("崩溃检查点", width=10, justify="right")
    table.add_column("待续跑节点", width=15)
    table.add_column("恢复方式", width=9)
    table.add_column("上游拉数", width=13, justify="right")
    table.add_column("终态结论", style="white", overflow="fold")

    for res in (report.sync_result, report.exit_result):
        if res.resumed_from_checkpoint:
            mode_str = "[bold green]断点续跑[/bold green]"
            cp_str = f"[bold green]{res.checkpoints_after_crash} 条[/bold green]"
            extract_str = f"[bold green]{res.extract_executions} 次(零重算)[/bold green]"
            next_str = ", ".join(res.next_nodes_after_crash) or "-"
        else:
            mode_str = "[bold red]从头重跑[/bold red]"
            cp_str = f"[bold red]{res.checkpoints_after_crash} 条(空)[/bold red]"
            extract_str = f"[bold red]{res.extract_executions} 次(重算)[/bold red]"
            next_str = "[dim]无（丢失）[/dim]"

        rec = escape(redact_text(res.final_recommendation, settings))
        table.add_row(
            f'"{res.durability}"',
            cp_str,
            next_str,
            mode_str,
            extract_str,
            f"[{res.final_risk_level.upper()}] {rec}",
        )
    console.print(table)

    console.print()
    console.print(
        Panel(
            '实证结论：durability="sync" 在每步 superstep 结束即同步刷盘，即便遭遇容器 OOM '
            "或 SIGKILL（exit=137）仍保留全部检查点并精准从 validate_rules 续跑；"
            'durability="exit" 运行期间零刷盘，硬崩溃后检查点为空，只能重新执行耗时上游节点。',
            title="工程选型提示",
            border_style="green",
            box=box.SQUARE,
        )
    )


def _render_time_travel(
    console: Console,
    settings: Settings,
    model_name: str,
    report: TimeTravelReport,
) -> None:
    console.print(
        f"[bold cyan]巡检任务：[/bold cyan]{report.job_id}  "
        f"[bold cyan]场景：[/bold cyan]time-travel  "
        f"[bold cyan]存储后端：[/bold cyan]{report.storage_backend}  "
        f"[bold cyan]模型：[/bold cyan]{model_name}  "
        f"[bold cyan]上游拉数总计：[/bold cyan]"
        f"[bold green]{report.extract_executions} 次[/bold green]\n"
    )

    # 1. 检查点时间线快照表
    tl_table = Table(
        title="get_state_history() 完整检查点时间线（含原主分支与分叉分支）",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    tl_table.add_column("Step", width=4, justify="right")
    tl_table.add_column("Checkpoint", width=11, style="cyan")
    tl_table.add_column("Parent CP", width=10, style="dim")
    tl_table.add_column("分支标识", width=16, style="bold white")
    tl_table.add_column("阈值", width=6, justify="right")
    tl_table.add_column("规则态", width=7, justify="center")
    tl_table.add_column("下一待执行节点", width=18, style="white", overflow="fold")

    for rec in report.timeline:
        cp_short = _short_cp(rec.checkpoint_id)
        if rec.checkpoint_id == report.fork_source_checkpoint_id:
            cp_cell = f"[bold yellow]{cp_short}*[/bold yellow]"
        elif rec.checkpoint_id == report.fork_created_checkpoint_id:
            cp_cell = f"[bold green]{cp_short}+[/bold green]"
        else:
            cp_cell = cp_short

        threshold_str = f"{rec.threshold:.1%}" if rec.threshold is not None else "-"
        status_style = (
            "bold red"
            if rec.rule_status == "alert"
            else "bold green"
            if rec.rule_status == "passed"
            else "dim"
        )
        next_label = ", ".join(rec.next_nodes) if rec.next_nodes else "[dim]END[/dim]"
        tl_table.add_row(
            str(rec.step),
            cp_cell,
            _short_cp(rec.parent_checkpoint_id),
            escape(rec.branch_label),
            threshold_str,
            f"[{status_style}]{rec.rule_status}[/{status_style}]",
            next_label,
        )
    console.print(tl_table)

    # 2. 原主分支 vs 时间旅行分叉分支对照表
    console.print()
    cmp_table = Table(
        title="原主分支 vs update_state(as_node='validate_rules') 分叉分支对照",
        box=box.SQUARE,
        border_style="cyan",
        header_style="bold cyan",
        expand=True,
    )
    cmp_table.add_column("分支", width=17, style="bold magenta")
    cmp_table.add_column("终态 CP", width=13, style="cyan")
    cmp_table.add_column("告警阈值", width=9, justify="right")
    cmp_table.add_column("规则 / 风险", width=15, justify="center")
    cmp_table.add_column("巡检研判结论", style="white", overflow="fold")

    for branch in (report.original_branch, report.forked_branch):
        badge = (
            f"[bold red]{branch.rule_status} / {branch.risk_level.upper()}[/bold red]"
            if branch.rule_status == "alert"
            else f"[bold green]{branch.rule_status} / {branch.risk_level.upper()}[/bold green]"
        )
        cmp_table.add_row(
            escape(branch.branch_label),
            _short_cp(branch.checkpoint_id),
            f"{branch.threshold:.1%}",
            badge,
            escape(redact_text(branch.recommendation, settings)),
        )
    console.print(cmp_table)

    console.print()
    preserved_badge = (
        "[bold green]YES（原分支终态快照完好保留，未被分叉篡改）[/bold green]"
        if report.original_branch_preserved
        else "[bold red]NO[/bold red]"
    )
    console.print(
        Panel(
            f"回溯锚点：{_short_cp(report.fork_source_checkpoint_id)}* -> "
            f"新分叉检查点：{_short_cp(report.fork_created_checkpoint_id)}+\n"
            f"原分支历史保真核验：{preserved_badge}",
            title="时间旅行不可变审计核验",
            border_style="green",
            box=box.SQUARE,
        )
    )


def _render_functional_compare(
    console: Console,
    settings: Settings,
    model_name: str,
    report: FunctionalCompareReport,
) -> None:
    console.print(
        f"[bold cyan]巡检任务：[/bold cyan]{report.job_id}  "
        f"[bold cyan]场景：[/bold cyan]functional-compare  "
        f"[bold cyan]存储后端：[/bold cyan]{report.storage_backend}  "
        f"[bold cyan]模型：[/bold cyan]{model_name}\n"
    )

    run_table = Table(
        title="Functional API（@entrypoint + @task）故障续跑与任务缓存实证",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    run_table.add_column("验证阶段", width=22, style="bold magenta")
    run_table.add_column("实测观测结果", style="white", overflow="fold")

    run_table.add_row(
        "1. 首次执行触发中断",
        f"[yellow]{escape(redact_text(report.crash_message, settings))}[/yellow]",
    )
    run_table.add_row(
        "2. 中断前上游拉数次数",
        f"extract_snapshot_task 已执行 {report.extract_executions_before_crash} 次并写入检查点缓存",
    )
    cache_status = (
        "[bold green]HIT（invoke(None) 续跑复用 @task 缓存，计数仍为 1 次）[/bold green]"
        if report.task_cache_hit
        else "[bold red]MISS[/bold red]"
    )
    run_table.add_row("3. 续跑 @task 缓存命中", cache_status)
    run_table.add_row(
        "4. 续跑终态巡检结论",
        (
            f"[bold red]{report.final_rule_status} / "
            f"{report.final_risk_level.upper()}[/bold red] · "
            f"{escape(redact_text(report.final_recommendation, settings))}"
        ),
    )
    console.print(run_table)

    console.print()
    cmp_table = Table(
        title="StateGraph vs Functional API 工程选型速查",
        box=box.SQUARE,
        border_style="cyan",
        header_style="bold cyan",
        expand=True,
    )
    cmp_table.add_column("维度", width=13, style="bold white")
    cmp_table.add_column("StateGraph（图编排）", ratio=1, overflow="fold")
    cmp_table.add_column("Functional API（@entrypoint/@task）", ratio=1, overflow="fold")

    cmp_table.add_row(
        "状态与控制流",
        "显式 TypedDict + Reducer + 条件边/Command",
        "原生 Python if/for/try 与局部变量",
    )
    cmp_table.add_row(
        "持久化与缓存",
        "按节点 superstep 落盘快照，支持时间旅行",
        "按 @task 粒度缓存副作用，支持断点续跑",
    )
    cmp_table.add_row(
        "最适用场景",
        "多分支回环、多智能体拓扑、可视化与分叉回溯",
        "已有线性/分支 Python 流程快速补齐持久化",
    )
    console.print(cmp_table)


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并运行 Lab 06 三大检查点与时间旅行实证场景。"""
    parser = argparse.ArgumentParser(
        prog="lab-06-time-travel",
        description="Lab 06：LangGraph 1.3 检查点、Durability、时间旅行与 Functional API 终端演示",
    )
    parser.add_argument(
        "--scenario",
        choices=("crash-resume", "time-travel", "functional-compare"),
        default="time-travel",
        help="内置巡检回溯演示场景（默认 time-travel）",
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
    tier: ModelTier = args.tier
    model_name = settings.llm_fast_model if tier == "fast" else settings.llm_smart_model

    if scenario == "crash-resume":
        report = run_crash_resume_demo(tier=tier, settings=settings)
        _render_crash_resume(console, settings, model_name, report)
    elif scenario == "time-travel":
        report_tt = run_time_travel_demo(tier=tier, settings=settings)
        _render_time_travel(console, settings, model_name, report_tt)
    else:
        report_fn = run_functional_compare_demo(tier=tier, settings=settings)
        _render_functional_compare(console, settings, model_name, report_fn)


if __name__ == "__main__":
    main()
