"""Lab 02 Rich 彩色终端实跑入口（lab-02-guardrails）。

支持 4 个独立击穿洋葱护栏各层的演示场景：
- `pii-audit`：输入/工具返回/输出三向 PII 脱敏与掩码审计；
- `pii-block`：中国大陆身份证号触发 `PIIDetectionError` 合规硬阻断；
- `resilience`：工具瞬态超时重试 + 主通道 503 重试耗尽自动降级至百炼 `qwen3.8-flash`；
- `context-budget`：多轮历史对话自动摘要 + 大体量交易流水 `ClearToolUsesEdit` 裁剪与预算监控。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import os
from typing import Literal

from langchain_core.messages import AIMessage, HumanMessage
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from lab_02_middleware_guardrails.agent import run_guarded_audit
from lab_02_middleware_guardrails.middlewares import TransientFaultChatModel
from lab_02_middleware_guardrails.schemas import GuardrailPolicyConfig, GuardrailRunReport
from langchain_learning.config import Settings, get_settings
from langchain_learning.models import get_chat_model
from langchain_learning.redaction import redact_text

_CONTEXT_HISTORY = [
    HumanMessage(content="第 1 轮：你好，我发现信用卡账单上有一笔疑似重复扣款。"),
    AIMessage(content="您好，请提供商户名称与大致金额，我先为您说明争议处理时效。"),
    HumanMessage(content="第 2 轮：商户是 CLOUD-RESERVE-DEMO，两分钟内连扣两笔 3280 元。"),
    AIMessage(content="收到，5000 元以内的重复扣款通常支持快速先行垫付并同步发起拒付调单。"),
    HumanMessage(content="第 3 轮：我已经上传了商户对账单，账户编号是 ACC-9081。"),
    AIMessage(content="已收到凭证，请告知争议工单号，我将拉取交易流水并做风控核验。"),
]


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _render_report(
    console: Console,
    settings: Settings,
    scenario: str,
    model_desc: str,
    report: GuardrailRunReport,
) -> None:
    console.print(
        f"[bold cyan]场景：[/bold cyan]{scenario}  "
        f"[bold cyan]模型通道：[/bold cyan]{model_desc}  "
        f"[bold cyan]模型调用：[/bold cyan]{report.model_calls} 次"
    )
    console.print(
        f"[dim]原始输入：{redact_text(report.raw_query, settings)}[/dim]\n"
        f"[green]模型实际收到：{redact_text(report.sanitized_query, settings)}[/green]\n"
    )

    event_table = Table(
        title="洋葱护栏执行事件审计表",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    event_table.add_column("#", width=3, justify="right")
    event_table.add_column("护栏层级", style="bold magenta", width=21, overflow="fold")
    event_table.add_column("动作", width=19, overflow="fold")
    event_table.add_column("耗时", width=7, justify="right", style="dim")
    event_table.add_column("审计详情", style="white", overflow="fold")

    for idx, ev in enumerate(report.events, start=1):
        action_style = "green"
        if "error" in ev.action or "failed" in ev.action:
            action_style = "yellow"
        elif "blocked" in ev.action or "limit" in ev.action:
            action_style = "bold red"
        elif "fallback" in ev.action or "cleared" in ev.action or "summarized" in ev.action:
            action_style = "bold cyan"
        elapsed_str = f"{ev.elapsed_ms:.0f}ms" if ev.elapsed_ms > 0 else "-"
        event_table.add_row(
            str(idx),
            ev.layer,
            f"[{action_style}]{ev.action}[/{action_style}]",
            elapsed_str,
            redact_text(ev.detail, settings),
        )
    console.print(event_table)

    if report.model_snapshots:
        console.print()
        snap_table = Table(
            title="内层探针 · 模型请求副本快照（ContextEditing / Summarization 观测）",
            box=box.SQUARE,
            border_style="cyan",
            header_style="bold cyan",
            expand=True,
        )
        snap_table.add_column("轮次", width=4, justify="right")
        snap_table.add_column("目标模型", style="magenta", width=28)
        snap_table.add_column("消息数", width=6, justify="right")
        snap_table.add_column("已含摘要", width=8, justify="center")
        snap_table.add_column("已裁剪工具数", width=12, justify="right")

        for snap in report.model_snapshots:
            snap_table.add_row(
                str(snap.call_index),
                snap.model_label,
                str(snap.message_count),
                "[bold green]YES[/bold green]" if snap.has_summary_message else "[dim]NO[/dim]",
                f"[bold cyan]{snap.cleared_tool_messages}[/bold cyan]"
                if snap.cleared_tool_messages > 0
                else "0",
            )
        console.print(snap_table)

    console.print()
    panel_title = (
        f"合规护栏硬阻断（{report.block_reason}）" if report.blocked else "脱敏后合规审计答复"
    )
    panel_border = "red" if report.blocked else "green"
    console.print(
        Panel(
            redact_text(report.final_answer, settings),
            title=panel_title,
            box=box.SQUARE,
            border_style=panel_border,
        )
    )


def _run_scenario(scenario: str, tier: Literal["fast", "smart"]) -> None:
    settings = get_settings()
    console = _build_console()
    model_name = settings.llm_fast_model if tier == "fast" else settings.llm_smart_model
    model_desc = f"{tier} ({model_name})"

    if scenario == "pii-audit":
        query = (
            "请审计争议工单 DSP-2026-3011，客户联系邮箱 alice.chen@example.test，"
            "争议卡号 4111-1111-1111-1111，预留手机 13800138000。"
            "请先查工单明细，再校验 3280 元是否符合风控快速暂赔规则并给出处置结论。"
        )
        policy = GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=False,
        )
        report = run_guarded_audit(query, tier=tier, policy=policy)
    elif scenario == "pii-block":
        query = "客户发来身份证号 110101199001011234 要求直接代查工单 DSP-2026-3011 并加急退款。"
        policy = GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=False,
            enable_cn_id_block=True,
        )
        report = run_guarded_audit(query, tier=tier, policy=policy, raise_on_block=False)
    elif scenario == "resilience":
        live_fast = get_chat_model(tier="fast", thinking=False, temperature=0.0, settings=settings)
        faulty_primary = TransientFaultChatModel.wrap(
            live_fast,
            fail_times=2,
            error_message="主通道 503 Service Unavailable",
            model_label="primary-channel (503-proxy)",
        )
        query = (
            "请立即核查争议工单 DSP-2026-3011，"
            "并调用 verify_risk_policy 核验 3280 元是否支持快速暂赔。"
        )
        policy = GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=False,
            model_max_retries=1,
            tool_max_retries=2,
            retry_initial_delay=0.1,
            verify_policy_fail_times=1,
        )
        report = run_guarded_audit(
            query,
            model=faulty_primary,
            fallback_model=live_fast,
            policy=policy,
        )
        model_desc = f"primary(fault) -> fallback({settings.llm_fast_model})"
    else:
        query = (
            "工单号是 DSP-2026-3011。请先调用 fetch_account_ledger 拉取账户 ACC-9081 "
            "近 18 条交易流水核对重复扣款，再调用 verify_risk_policy 核验 3280 元风控规则，"
            "最后给出简洁处置结论。"
        )
        policy = GuardrailPolicyConfig(
            enable_summarization=True,
            enable_context_editing=True,
            summary_trigger_messages=6,
            summary_keep_messages=2,
            clear_tool_trigger_tokens=500,
            clear_tool_keep=1,
            max_model_calls=5,
            max_tool_calls=5,
        )
        report = run_guarded_audit(
            query,
            history_messages=_CONTEXT_HISTORY,
            tier=tier,
            policy=policy,
        )

    _render_report(console, settings, scenario, model_desc, report)


def main(argv: list[str] | None = None) -> None:
    """解析参数并运行 Lab 02 生产护栏实跑场景。"""
    parser = argparse.ArgumentParser(
        prog="lab-02-guardrails",
        description="Lab 02：金融/客服敏感工单审计与 Middleware 洋葱护栏实跑入口",
    )
    parser.add_argument(
        "--scenario",
        choices=("pii-audit", "pii-block", "resilience", "context-budget"),
        default="pii-audit",
        help="演示场景：pii-audit（三向脱敏）、pii-block（身份证阻断）、resilience（重试与降级）、context-budget（摘要与裁剪）",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="fast",
        help="默认模型能力档位（fast 或 smart）",
    )
    args = parser.parse_args(argv)
    _run_scenario(args.scenario, args.tier)


if __name__ == "__main__":
    main()
