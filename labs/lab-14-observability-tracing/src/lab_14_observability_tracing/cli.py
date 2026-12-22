"""Lab 14 Rich 彩色终端实跑入口（lab-14-trace）。

提供两类运行场景：
- `diagnose`：调用真实模型工厂（默认 `fast` 档位 `qwen3.8-flash`），端到端执行发布前巡检、
  慢节点画像（默认 250ms）、金丝雀瞬态重试与人工审批恢复，同步输出 OpenInference 慢节点
  耗时分布表与 Langfuse v5 跨中断单 Trace 串联诊断摘要；
- `offline-assert`：100% 离线确定性回归演示，自动注入模拟敏感词验证双后端 Span 属性脱敏、
  父子层级与跨中断 `trace_id` 一致性。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from langchain_core.messages import AIMessage
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from lab_14_observability_tracing.diagnosis import run_observability_diagnosis
from lab_14_observability_tracing.schemas import (
    ModelTier,
    ReleaseChangeRequest,
    ScenarioName,
    TraceDiagnosisReport,
)
from langchain_learning import ScriptedToolChatModel, Settings, get_settings, redact_text


def _build_console() -> Console:
    """构造禁用 Windows 旧版退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _render_report(
    console: Console,
    report: TraceDiagnosisReport,
    *,
    scenario: ScenarioName,
    tier_label: str,
    settings: Settings,
) -> None:
    """以紧凑清晰的 Rich 卡片与表格展示慢节点耗时、重试计数与跨中断串联校验结果。"""
    header_lines = [
        f"[bold cyan]目标变更[/bold cyan]：{escape(report.service)} {escape(report.version)}  "
        f"[bold cyan]场景[/bold cyan]：{scenario}  "
        f"[bold cyan]模型[/bold cyan]：{escape(tier_label)}",
        f"[bold cyan]业务线程[/bold cyan]：{escape(report.thread_id)}  "
        f"[bold cyan]最终状态[/bold cyan]：[bold green]{report.status.upper()}[/bold green]",
        f"[bold cyan]Langfuse Trace ID[/bold cyan]：[yellow]{report.langfuse_trace_id}[/yellow]",
    ]
    console.print(
        Panel(
            "\n".join(header_lines),
            title="Lab 14 · 发布前变更巡检可观测慢节点诊断",
            border_style="cyan",
            box=box.SQUARE,
        )
    )

    # 1. TOP 慢节点与核心操作耗时分布表
    slow_table = Table(
        title="OpenInference 核心操作耗时 TOP 分布（Tool / LLM Span）",
        box=box.SQUARE,
        expand=True,
        show_lines=False,
    )
    slow_table.add_column("#", justify="right", style="bold", width=3)
    slow_table.add_column("Span 名称", style="cyan", no_wrap=True)
    slow_table.add_column("类型", style="magenta", width=6)
    slow_table.add_column("耗时 (ms)", justify="right", style="yellow", width=11)
    slow_table.add_column("占比", justify="right", style="green", width=8)
    slow_table.add_column("状态", width=8)

    for idx, entry in enumerate(report.top_slow_nodes, start=1):
        status_markup = (
            "[bold red]ERROR[/bold red]"
            if entry.status == "ERROR"
            else f"[green]{escape(entry.status)}[/green]"
        )
        slow_table.add_row(
            str(idx),
            escape(entry.name),
            escape(entry.span_kind),
            f"{entry.duration_ms:.2f}",
            f"{entry.share_pct:.1f}%",
            status_markup,
        )
    console.print(slow_table)

    # 2. 双后端遥测与跨中断串联核验表
    verify_table = Table(
        title="双隔离观测上下文与跨中断串联核验",
        box=box.SQUARE,
        expand=True,
        show_lines=False,
    )
    verify_table.add_column("核验维度", style="bold", width=26)
    verify_table.add_column("结论", width=12)
    verify_table.add_column("实测详情")

    unified_badge = (
        "[bold green]UNIFIED[/bold green]"
        if report.cross_interrupt_trace_unified
        else "[bold red]SPLIT[/bold red]"
    )
    redact_badge = (
        "[bold green]PASS[/bold green]"
        if report.redaction_verified
        else "[bold red]FAIL[/bold red]"
    )
    oi_mode = "Phoenix OTLP HTTP + Memory" if report.phoenix_exported else "In-Memory Only"
    lf_mode = "Langfuse v5 OTLP + Memory" if report.langfuse_exported else "In-Memory Only"

    verify_table.add_row(
        "OpenInference Span 采集",
        "[green]OK[/green]",
        f"共捕获 {report.openinference_span_count} 条 Span（{oi_mode}）",
    )
    verify_table.add_row(
        "最慢巡检工具归因",
        "[yellow]BOTTLENECK[/yellow]",
        f"{escape(report.slowest_tool_name)}（慢诊断瓶颈清晰可见）",
    )
    verify_table.add_row(
        "金丝雀探针瞬态重试",
        "[green]RECOVERED[/green]",
        f"attempts={report.canary_attempts}，retries={report.canary_retries}"
        "（RetryPolicy 自动恢复）",
    )
    verify_table.add_row(
        "Langfuse 跨中断串联",
        unified_badge,
        f"Round1={len(report.round1_langfuse_trace_ids)} 组 / "
        f"Round2={len(report.round2_langfuse_trace_ids)} 组"
        f"（{lf_mode}，共 {report.langfuse_span_count} 条）",
    )
    verify_table.add_row(
        "敏感属性与事件脱敏",
        redact_badge,
        "全部导出 Span 属性与异常事件经 redact_text 校验零明文泄露",
    )
    console.print(verify_table)

    # 3. 审批前后两轮模型结论摘要（脱敏输出）
    safe_audit = redact_text(report.audit_summary, settings=settings)
    safe_bulletin = redact_text(report.release_bulletin, settings=settings)
    console.print(
        Panel(
            f"[bold yellow]Round 1 · 审批前风险研判[/bold yellow]\n{escape(safe_audit)}\n\n"
            f"[bold green]Round 2 · 批准恢复后签发通告[/bold green]\n{escape(safe_bulletin)}",
            title="人工介入（HITL）跨中断执行摘要",
            border_style="green",
            box=box.SQUARE,
        )
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lab-14-trace",
        description="Lab 14：发布前变更巡检可观测慢节点诊断与跨中断单 Trace 串联 CLI",
    )
    parser.add_argument(
        "--scenario",
        choices=("diagnose", "offline-assert"),
        default="diagnose",
        help="运行场景：diagnose（真网模型实跑并按环境上报）或 offline-assert（零外网离线回归）",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="fast",
        help="模型档位（diagnose 场景生效，默认 fast 对应 qwen3.8-flash）",
    )
    parser.add_argument(
        "--slow-ms",
        type=float,
        default=250.0,
        help="慢诊断工具 profile_db_migration_lock 注入延迟毫秒数（默认 250）",
    )
    parser.add_argument(
        "--service",
        default="checkout-api",
        help="目标发布服务名称（默认 checkout-api）",
    )
    parser.add_argument(
        "--version",
        default="v2.14.0",
        help="目标发布版本号（默认 v2.14.0）",
    )
    parser.add_argument(
        "--thread-id",
        default=None,
        help="可选固定业务 thread_id（默认自动生成唯一 ID）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """执行 Lab 14 可观测慢节点诊断 CLI 并返回进程退出码。"""
    args = _build_parser().parse_args(argv)
    console = _build_console()
    scenario: ScenarioName = args.scenario
    tier: ModelTier = args.tier

    if scenario == "offline-assert":
        probe_secret = "mock-probe-secret-9999"
        offline_settings = Settings(_env_file=None, REDACT_EXTRA_SECRETS=probe_secret)
        fake_model = ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content=(
                        f"预检发现 profile_db_migration_lock 为主要慢节点，"
                        f"金丝雀探针经 1 次重试已恢复健康（校验令牌 {probe_secret} 已屏蔽）。"
                    )
                ),
                AIMessage(
                    content=(
                        f"{args.service} {args.version} 已获 SRE 批准签发上线，"
                        "请持续观察发布后 15 分钟数据库锁等待指标。"
                    )
                ),
            ]
        )
        req = ReleaseChangeRequest(
            service=args.service,
            version=args.version,
            change_summary=f"离线脱敏与跨中断 Trace 回归测试（模拟凭据 {probe_secret}）",
        )
        report = run_observability_diagnosis(
            req,
            model=fake_model,
            settings=offline_settings,
            db_path=":memory:",
            thread_id=args.thread_id,
            slow_delay_ms=args.slow_ms,
            canary_fail_times=1,
            capture_in_memory=True,
            export_remote=False,
            probe_secrets=(probe_secret,),
        )
        _render_report(
            console,
            report,
            scenario=scenario,
            tier_label="ScriptedToolChatModel (Offline)",
            settings=offline_settings,
        )
        if not (report.cross_interrupt_trace_unified and report.redaction_verified):
            return 1
        return 0

    cfg = get_settings()
    model_name = cfg.llm_fast_model if tier == "fast" else cfg.llm_smart_model
    req = ReleaseChangeRequest(
        service=args.service,
        version=args.version,
        change_summary="新增订单分表索引并收紧数据库连接池等待超时至 2s",
    )
    report = run_observability_diagnosis(
        req,
        tier=tier,
        settings=cfg,
        thread_id=args.thread_id,
        slow_delay_ms=args.slow_ms,
        canary_fail_times=1,
        capture_in_memory=True,
        export_remote=True,
    )
    _render_report(
        console,
        report,
        scenario=scenario,
        tier_label=f"{model_name} ({tier})",
        settings=cfg,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
