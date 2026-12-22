"""Lab 05 追加式多通道流式排障终端（lab-05-stream-diag）。

通过 `on_event` 实时回调边到达边追加打印四通道事件流（带毫秒时间戳与彩色通道徽章），
结束后追加四通道事件计数汇总表与最终根因报告面板，避免 Rich.Live 清屏丢过程，
同时兼顾交互实时观测与双模静态实证截图清晰度。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import asyncio
import os

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table

from lab_05_streaming_events.graph import (
    SCENARIO_PROMPTS,
    ModelTier,
    arun_stream_diagnosis,
    run_stream_diagnosis,
)
from lab_05_streaming_events.schemas import (
    ScenarioName,
    StreamDiagnosisReport,
    StreamEventRecord,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _channel_badge(ev: StreamEventRecord) -> str:
    if ev.channel == "custom":
        return "[bold magenta][CUSTOM][/bold magenta]"
    if ev.channel == "tools":
        if ev.event_type == "tool-error":
            return "[bold red][TOOL! ][/bold red]"
        if ev.event_type == "tool-output-delta":
            return "[bold yellow][TOOL Δ][/bold yellow]"
        return "[yellow][TOOL  ][/yellow]"
    if ev.channel == "updates":
        return "[cyan][UPDATE][/cyan]"
    return "[bold green][TOKEN ][/bold green]"


class _LiveAppendPrinter:
    """实时追加式事件流打印器：非 Token 事件即时输出，连续 Token 块展示首两片后实时聚合刷新。"""

    def __init__(self, console: Console, settings: Settings) -> None:
        self._console = console
        self._settings = settings
        self._token_burst: list[StreamEventRecord] = []

    def _print_line(
        self,
        *,
        seq_label: str,
        elapsed_ms: float,
        badge: str,
        source: str,
        event_type: str,
        summary: str,
        is_error: bool = False,
    ) -> None:
        safe_summary = escape(redact_text(summary, self._settings))
        if is_error:
            safe_summary = f"[bold red]{safe_summary}[/bold red]"
        self._console.print(
            f"[dim]{seq_label:>6} {elapsed_ms:>6.0f}ms[/dim] {badge} "
            f"[bold]{escape(source)}[/bold][dim]({escape(event_type)})[/dim] {safe_summary}"
        )

    def flush_tokens(self) -> None:
        """当一段连续 Token 流结束或整条流收口时，立即追加输出剩余分片的聚合摘要行。"""
        if len(self._token_burst) > 2:
            tail = self._token_burst[2:]
            first_idx = tail[0].payload.get("chunk_index", 3)
            last_idx = tail[-1].payload.get("chunk_index", len(self._token_burst))
            tail_text = "".join(item.summary for item in tail).replace("\n", " ")
            preview = tail_text if len(tail_text) <= 38 else f"{tail_text[:35]}..."
            self._print_line(
                seq_label=f"{tail[0].seq}-{tail[-1].seq}",
                elapsed_ms=tail[-1].elapsed_ms,
                badge="[bold green][TOKEN ][/bold green]",
                source=tail[0].source,
                event_type=f"chunk#{first_idx}..{last_idx}",
                summary=f"持续流式聚合 {len(tail)} 块（共 {len(tail_text)} 字）：{preview}",
            )
        self._token_burst.clear()

    def handle_event(self, ev: StreamEventRecord) -> None:
        """供 `run_stream_diagnosis` / `arun_stream_diagnosis` 实时回调的逐事件输出钩子。"""
        if ev.channel == "messages":
            self._token_burst.append(ev)
            if len(self._token_burst) <= 2:
                chunk_idx = ev.payload.get("chunk_index", len(self._token_burst))
                self._print_line(
                    seq_label=str(ev.seq),
                    elapsed_ms=ev.elapsed_ms,
                    badge=_channel_badge(ev),
                    source=ev.source,
                    event_type=f"chunk#{chunk_idx}",
                    summary=f"增量分片：{ev.summary!r}",
                )
            return

        self.flush_tokens()
        self._print_line(
            seq_label=str(ev.seq),
            elapsed_ms=ev.elapsed_ms,
            badge=_channel_badge(ev),
            source=ev.source,
            event_type=ev.event_type,
            summary=ev.summary,
            is_error=(ev.channel == "tools" and ev.event_type == "tool-error"),
        )


def _render_footer(
    console: Console,
    settings: Settings,
    report: StreamDiagnosisReport,
) -> None:
    """在实时事件流结束后追加四通道计数汇总表与最终根因诊断面板。"""
    console.print()
    stats = report.stats
    summary_table = Table(
        title=f"四通道事件计数汇总（总耗时 {report.total_elapsed_ms:.0f}ms）",
        box=box.SQUARE,
        border_style="cyan",
        header_style="bold cyan",
        expand=True,
    )
    summary_table.add_column("流通道", width=12, style="bold magenta")
    summary_table.add_column("原生协议机制", width=30)
    summary_table.add_column("捕获统计", style="white", overflow="fold")

    summary_table.add_row(
        "custom",
        "get_stream_writer() 业务进度",
        f"共 {stats.custom_events} 条阶段进度事件（15% -> 100%）",
    )
    err_part = (
        f"[bold red]error={stats.tool_errors}[/bold red]" if stats.tool_errors > 0 else "error=0"
    )
    summary_table.add_row(
        "tools",
        "ToolRuntime.emit_output_delta",
        (
            f"started={stats.tool_started}  delta={stats.tool_output_deltas}  "
            f"finished={stats.tool_finished}  {err_part}"
        ),
    )
    summary_table.add_row(
        "updates",
        "节点完成增量状态快照",
        f"共 {stats.update_events} 次节点状态增量更新",
    )
    summary_table.add_row(
        "messages",
        "AIMessageChunk 逐块过滤聚合",
        (
            f"有效文本分片 {stats.message_chunks} 块（共 {len(report.final_report)} 字），"
            f"已过滤非报告/工具回显块 {stats.ignored_message_events} 条"
        ),
    )
    console.print(summary_table)

    console.print()
    border = "yellow" if stats.tool_errors > 0 else "green"
    panel_title = (
        "流式聚合根因诊断报告（含工具异常降级分析）"
        if stats.tool_errors > 0
        else "流式聚合根因诊断报告"
    )
    console.print(
        Panel(
            escape(redact_text(report.final_report, settings)),
            title=panel_title,
            border_style=border,
            box=box.SQUARE,
        )
    )


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并实时追加输出四通道排障事件流。"""
    parser = argparse.ArgumentParser(
        prog="lab-05-stream-diag",
        description="Lab 05：LangGraph 1.3 四通道原生流式实时排障终端演示",
    )
    parser.add_argument(
        "--scenario",
        choices=tuple(SCENARIO_PROMPTS),
        default="incident",
        help="内置排障流演示场景（默认 incident）",
    )
    parser.add_argument(
        "--async-mode",
        action="store_true",
        help="切换为异步 astream 消费入口（默认同步 stream）",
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
    service_name, _ = SCENARIO_PROMPTS[scenario]
    model_name = settings.llm_fast_model if tier == "fast" else settings.llm_smart_model
    mode_label = "async astream" if args.async_mode else "sync stream"

    console.print(
        f"[bold cyan]故障服务：[/bold cyan]{service_name}  "
        f"[bold cyan]场景：[/bold cyan]{scenario}  "
        f"[bold cyan]流模式：[/bold cyan]{mode_label}  "
        f"[bold cyan]模型：[/bold cyan]{model_name}"
    )
    console.print(
        Rule(
            r"实时追加事件流（stream_mode=\[messages, updates, tools, custom]）",
            style="bright_blue",
        )
    )

    printer = _LiveAppendPrinter(console, settings)
    if args.async_mode:
        report = asyncio.run(
            arun_stream_diagnosis(
                scenario=scenario,
                tier=tier,
                settings=settings,
                on_event=printer.handle_event,
            )
        )
    else:
        report = run_stream_diagnosis(
            scenario=scenario,
            tier=tier,
            settings=settings,
            on_event=printer.handle_event,
        )
    printer.flush_tokens()
    _render_footer(console, settings, report)


if __name__ == "__main__":
    main()
