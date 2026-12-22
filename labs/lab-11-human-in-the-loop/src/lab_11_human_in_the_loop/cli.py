"""Lab 11 Rich 彩色终端实跑入口（lab-11-hitl）。

默认采用内置审批剧本零阻塞跑通双轨实证（适配视觉资产流水线自动化采集），
追加 `--interactive` 时可在终端手工输入审批决策体验真实人工介入（Human-in-the-Loop）：
- `native`：LangGraph 1.3 `interrupt(response_schema=ChangeApprovalDecision)`、
  `is_invalid_resume` 无损重填、驳回重拟、人工 `edit` 修正与独立 `execute_change` 幂等重放；
- `middleware`：LangChain 1.7 `HumanInTheLoopMiddleware(interrupt_mode="per_call", when=...)`
  只读/预发零中断自动放行、生产高危 `edit` 修正与 `reject` 拦截；
- `all`：依次运行主轨与对照轨。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import os
from typing import Any

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from lab_11_human_in_the_loop.approval_graph import run_change_approval_workflow
from lab_11_human_in_the_loop.middleware_hitl import run_middleware_hitl_workflow
from lab_11_human_in_the_loop.schemas import (
    MiddlewareHitlReport,
    ModelTier,
    NativeApprovalReport,
    ScenarioName,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _prompt_optional_int(prompt_text: str) -> int | None:
    """循环读取可选正整数输入，捕获非数字输入避免中断交互流程。"""
    while True:
        raw = input(prompt_text).strip()
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError:
            print("输入格式错误，请输入合法整数或直接回车跳过。")


def _prompt_native_decision(
    console: Console,
    payload: dict[str, Any],
    _schema: dict[str, Any] | None,
    round_no: int,
) -> dict[str, Any]:
    """`--interactive` 模式下在终端交互收集主轨审批决策（默认 Fail-Closed 为 reject）。"""
    console.print(
        Panel(
            f"变更单：{payload['change_id']}（v{payload['plan_version']}）\n"
            f"服务/环境：{payload['service']} / {payload['environment']}"
            f"（风险：{payload['risk_level']}）\n"
            f"拟议参数：{payload['target_replicas']} 副本 / {payload['canary_percent']}% 灰度\n"
            f"摘要：{payload['summary']}",
            title=f"第 {round_no} 轮人工审批暂停（interrupt）",
            border_style="yellow",
            box=box.SQUARE,
        )
    )
    action = input("请输入决策 [approve/edit/reject] (默认 reject): ").strip() or "reject"
    reviewer = input("审批人标识 (默认 sre-human): ").strip() or "sre-human"
    reason = input("审批备注或驳回理由: ").strip()
    decision: dict[str, Any] = {
        "action": action,
        "reviewer": reviewer,
        "reason": reason,
    }
    if action == "edit":
        edited_rep = _prompt_optional_int(f"修正副本数（留空保持 {payload['target_replicas']}）: ")
        edited_can = _prompt_optional_int(f"修正灰度比例（留空保持 {payload['canary_percent']}）: ")
        if edited_rep is not None:
            decision["edited_replicas"] = edited_rep
        if edited_can is not None:
            decision["edited_canary_percent"] = edited_can
    return decision


def _prompt_middleware_decision(
    console: Console,
    intr_value: dict[str, Any],
    _schema: dict[str, Any] | None,
) -> dict[str, Any]:
    """`--interactive` 模式下在终端交互收集对照轨审批决策（严格校验选项，默认 Fail-Closed）。"""
    args = dict(intr_value.get("args", {}))
    console.print(
        Panel(
            f"工具：{intr_value.get('name')}\n参数：{args}\n说明：{intr_value.get('description')}",
            title="HumanInTheLoopMiddleware (per_call) 工具拦截",
            border_style="yellow",
            box=box.SQUARE,
        )
    )
    allowed = {"approve", "edit", "reject", "respond"}
    while True:
        decision_type = (
            input("请输入决策 [approve/edit/reject/respond] (默认 reject): ").strip() or "reject"
        )
        if decision_type in allowed:
            break
        console.print(
            f"[red]无效决策 '{escape(decision_type)}'，请从 {sorted(allowed)} 中选择。[/red]"
        )

    if decision_type == "edit":
        edited_rep = _prompt_optional_int(f"修正副本数（留空保持 {args.get('replicas')}）: ")
        if edited_rep is not None:
            args["replicas"] = edited_rep
        return {
            "type": "edit",
            "edited_action": {"name": intr_value.get("name"), "args": args},
        }
    if decision_type == "reject":
        msg = input("驳回理由: ").strip() or "审批人拒绝该生产操作。"
        return {"type": "reject", "message": msg}
    if decision_type == "respond":
        msg = input("人工代答内容: ").strip() or "已由人工离线处理完毕。"
        return {"type": "respond", "message": msg}
    return {"type": "approve"}


def _render_native_report(
    console: Console,
    settings: Settings,
    model_name: str,
    report: NativeApprovalReport,
) -> None:
    console.print(
        f"[bold cyan]线程：[/bold cyan]{report.thread_id}  "
        f"[bold cyan]场景：[/bold cyan]native (StateGraph interrupt)  "
        f"[bold cyan]存储：[/bold cyan]{report.storage_backend}  "
        f"[bold cyan]模型：[/bold cyan]{model_name}\n"
    )

    step_table = Table(
        title="主轨人工介入闭环：强校验重填 → 驳回重拟 → 参数修正 → 独立幂等执行",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    step_table.add_column("#", width=3, justify="right", style="bold magenta")
    step_table.add_column("阶段", width=23)
    step_table.add_column("执行实证细节", style="white", overflow="fold")

    phase_labels = {
        "interrupt": "[bold yellow]INTERRUPT 暂停[/bold yellow]",
        "invalid_resume_rejected": "[bold red]INVALID_RESUME 拦截[/bold red]",
        "resumed": "[bold green]COMMAND 恢复[/bold green]",
        "idempotent_replay": "[bold cyan]IDEMPOTENT 重放验证[/bold cyan]",
    }
    for item in report.steps:
        step_table.add_row(
            str(item.step),
            phase_labels.get(item.phase, item.phase),
            escape(redact_text(item.detail, settings)),
        )
    console.print(step_table)

    console.print()
    summary_table = Table(
        title="终态审计与幂等账本核验",
        box=box.SQUARE,
        border_style="green",
        header_style="bold green",
        expand=True,
    )
    summary_table.add_column("变更单 / 幂等键", width=20, style="bold cyan")
    summary_table.add_column("终态", width=10)
    summary_table.add_column("重拟次数", width=8, justify="right")
    summary_table.add_column("最终参数", width=18)
    summary_table.add_column("真实执行", width=9, justify="right")
    summary_table.add_column("重放去重", width=10)

    status_badge = (
        "[bold green]EXECUTED[/bold green]"
        if report.status == "executed"
        else "[bold red]ABORTED[/bold red]"
    )
    replay_badge = (
        "[bold green]dedup=True[/bold green]"
        if report.replay_receipt is not None and report.replay_receipt.deduplicated
        else "[dim]N/A[/dim]"
    )
    summary_table.add_row(
        f"{report.final_plan.idempotency_key}",
        status_badge,
        f"{report.replan_count} (v{report.plan_version})",
        f"{report.final_plan.target_replicas} 副本 / {report.final_plan.canary_percent}% 灰度",
        f"[bold green]{report.ledger_execution_count} 次[/bold green]",
        replay_badge,
    )
    console.print(summary_table)

    console.print()
    console.print(
        Panel(
            escape(redact_text(report.final_summary, settings)),
            title="主轨结论",
            border_style="green",
            box=box.SQUARE,
        )
    )


def _render_middleware_report(
    console: Console,
    settings: Settings,
    model_name: str,
    report: MiddlewareHitlReport,
) -> None:
    console.print(
        f"[bold cyan]线程前缀：[/bold cyan]{report.thread_id}  "
        f"[bold cyan]场景：[/bold cyan]middleware (per_call + when)  "
        f"[bold cyan]存储：[/bold cyan]{report.storage_backend}  "
        f"[bold cyan]模型：[/bold cyan]{model_name}\n"
    )

    table = Table(
        title="对照轨 HumanInTheLoopMiddleware(interrupt_mode='per_call', when=...) 实证",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    table.add_column("实证轮次", width=18, style="bold magenta", overflow="fold")
    table.add_column("环境", width=7)
    table.add_column("门控", width=6)
    table.add_column("Schema", width=6)
    table.add_column("决策", width=13)
    table.add_column("工具回执", style="white", overflow="fold")

    for rec in report.records:
        gate = (
            "[bold yellow]PAUSED[/bold yellow]"
            if rec.interrupted
            else "[bold green]PASS[/bold green]"
        )
        schema_txt = "[green]YES[/green]" if rec.has_response_schema else "[dim]-[/dim]"
        label = escape(rec.decision_label or rec.decision_type)
        color = {
            "auto_approved": "green",
            "edit": "cyan",
            "reject": "red",
            "approve": "green",
            "respond": "yellow",
        }.get(rec.decision_type, "white")
        decision_style = f"[{color}]{label}[/{color}]"
        table.add_row(
            escape(rec.turn_label),
            escape(rec.environment),
            gate,
            schema_txt,
            decision_style,
            escape(redact_text(rec.tool_output, settings)),
        )
    console.print(table)

    console.print()
    console.print(
        Panel(
            escape(redact_text(report.final_summary, settings)),
            title="对照轨结论（真实生效清单）",
            border_style="green",
            box=box.SQUARE,
        )
    )


def main(argv: list[str] | None = None) -> None:
    """CLI 主入口。"""
    parser = argparse.ArgumentParser(
        prog="lab-11-hitl",
        description="Lab 11：人工介入（HITL）审批门控与幂等执行双轨实证",
    )
    parser.add_argument(
        "--scenario",
        choices=("native", "middleware", "all"),
        default="all",
        help="选择运行场景：native（原生 interrupt）、middleware（条件门控）或 all（双轨）",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="fast",
        help="模型档位（默认 fast）",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="开启终端手工交互审批（默认采用内置审批剧本零阻塞跑完全链路）",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    tier: ModelTier = args.tier
    scenario: ScenarioName = args.scenario
    model_name = settings.llm_fast_model if tier == "fast" else settings.llm_smart_model
    console = _build_console()

    if scenario in ("native", "all"):
        native_provider = (
            (lambda payload, schema, rnd: _prompt_native_decision(console, payload, schema, rnd))
            if args.interactive
            else None
        )
        native_report = run_change_approval_workflow(
            tier=tier,
            settings=settings,
            decision_provider=native_provider,
        )
        _render_native_report(console, settings, model_name, native_report)

    if scenario == "all":
        console.print()

    if scenario in ("middleware", "all"):
        mw_provider = (
            (lambda value, schema: _prompt_middleware_decision(console, value, schema))
            if args.interactive
            else None
        )
        mw_report = run_middleware_hitl_workflow(
            tier=tier,
            settings=settings,
            decision_provider=mw_provider,
        )
        _render_middleware_report(console, settings, model_name, mw_report)


if __name__ == "__main__":
    main()
