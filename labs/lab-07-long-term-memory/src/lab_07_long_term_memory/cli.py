"""Lab 07 Rich 彩色终端实跑入口（lab-07-memory-assistant）。

支持 2 个核心实证场景：
- `cross-thread`：演示 `thread-A` 学习规范与偏好 -> `thread-B` 全新空会话跨线程语义回忆 ->
  按原稳定 key 幂等覆写更新 -> `thread-C` 验证最新偏好生效且无旧副本堆积；
- `isolation`：演示同团队 `alice` 与 `bob` 共享团队规范，而个人偏好与历史排障片段严格隔离不串台。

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

from lab_07_long_term_memory.graph import run_cross_thread_demo, run_isolation_demo
from lab_07_long_term_memory.schemas import (
    CrossThreadDemoReport,
    IsolationDemoReport,
    MemoryTurnReport,
    ModelTier,
    ScenarioName,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _scope_badge(scope: str) -> str:
    if scope == "team_standards":
        return "[bold cyan]TEAM[/bold cyan]"
    if scope == "user_preferences":
        return "[bold magenta]PREF[/bold magenta]"
    return "[yellow]EPISODE[/yellow]"


def _format_recalled_brief(turn: MemoryTurnReport) -> str:
    if not turn.recalled_memories:
        return "[dim]0 条（空库）[/dim]"
    parts: list[str] = []
    for item in turn.recalled_memories:
        score_str = f"({item.score:.2f})" if item.score is not None else ""
        parts.append(f"{_scope_badge(item.scope)} {escape(item.key)}{score_str}")
    return "\n".join(parts)


def _compact_tool_action(action: str) -> str:
    """将工具动作审计字符串压缩为易读单行，避免窄列中硬断词。"""
    return (
        action.replace("remember_preference:", "")
        .replace("forget_memory:", "")
        .replace("team_standards/", "team/")
        .replace("user_preferences/", "pref/")
        .replace("user_episodes/", "ep/")
    )


def _render_cross_thread(
    console: Console,
    settings: Settings,
    model_name: str,
    report: CrossThreadDemoReport,
) -> None:
    console.print(
        f"[bold cyan]场景：[/bold cyan]cross-thread  "
        f"[bold cyan]团队/用户：[/bold cyan]{report.team_id} / {report.user_id}  "
        f"[bold cyan]存储：[/bold cyan]{report.storage_backend}  "
        f"[bold cyan]模型：[/bold cyan]{model_name} + {settings.embedding_model}\n"
    )

    # 1. 跨线程 4 轮对话流转与语义回忆表
    turns_table = Table(
        title="跨线程短期会话（Checkpointer）与长期记忆（Memory Store）协同实证",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    turns_table.add_column("会话线程", width=13, style="bold white")
    turns_table.add_column("语义回忆命中", width=26, overflow="fold")
    turns_table.add_column("记忆工具动作", width=20, style="yellow", overflow="fold")
    turns_table.add_column("助理回复摘要", ratio=1, overflow="fold")

    turn_rows: list[tuple[str, MemoryTurnReport]] = [
        ("Thread-A\n(学习写入)", report.thread_a_learn),
        ("Thread-B#1\n(跨线程回忆)", report.thread_b_recall),
        ("Thread-B#2\n(同Key覆写)", report.thread_b_update),
        ("Thread-C\n(新线程复验)", report.thread_c_verify),
    ]
    for label, turn in turn_rows:
        actions = (
            "\n".join(escape(_compact_tool_action(act)) for act in turn.tool_actions)
            if turn.tool_actions
            else "[dim]-[/dim]"
        )
        reply = escape(redact_text(turn.reply, settings))
        turns_table.add_row(label, _format_recalled_brief(turn), actions, reply)
    console.print(turns_table)

    # 2. 终态长期记忆快照表（验证同 key 幂等 Upsert 无重复堆积）
    console.print()
    store_table = Table(
        title="终态长期记忆 Store 快照（验证同 Key 覆写无重复堆积）",
        box=box.SQUARE,
        border_style="cyan",
        header_style="bold cyan",
        expand=True,
    )
    store_table.add_column("作用域", width=8, justify="center")
    store_table.add_column("逻辑 Key", width=18, style="bold white")
    store_table.add_column("命名空间", width=34, style="dim", overflow="fold")
    store_table.add_column("持久化正文", ratio=1, overflow="fold")

    for item in [*report.final_team_standards, *report.final_user_preferences]:
        store_table.add_row(
            _scope_badge(item.scope),
            escape(item.key),
            escape(item.namespace),
            escape(redact_text(item.text, settings)),
        )
    console.print(store_table)


def _render_isolation(
    console: Console,
    settings: Settings,
    model_name: str,
    report: IsolationDemoReport,
) -> None:
    console.print(
        f"[bold cyan]场景：[/bold cyan]isolation  "
        f"[bold cyan]团队：[/bold cyan]{report.team_id}  "
        f"[bold cyan]存储：[/bold cyan]{report.storage_backend}  "
        f"[bold cyan]模型：[/bold cyan]{model_name} + {settings.embedding_model}\n"
    )

    # 1. 同问双用户语义召回与回复对照表
    cmp_table = Table(
        title="同团队多用户命名空间隔离实证（Alice vs Bob 提问同一研发问题）",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    cmp_table.add_column("用户身份", width=9, style="bold white")
    cmp_table.add_column("语义回忆命中（相似度）", width=28, overflow="fold")
    cmp_table.add_column("助理答复摘要", ratio=1, overflow="fold")

    for user_label, turn in (("alice", report.alice_turn), ("bob", report.bob_turn)):
        cmp_table.add_row(
            user_label,
            _format_recalled_brief(turn),
            escape(redact_text(turn.reply, settings)),
        )
    console.print(cmp_table)

    # 2. 隔离边界核验面板
    console.print()
    alice_keys = ", ".join(item.key for item in report.alice_turn.recalled_memories)
    bob_keys = ", ".join(item.key for item in report.bob_turn.recalled_memories)
    status_badge = (
        "[bold green]PASS（团队规范双向共享，Alice 私有偏好与历史片段对 Bob 零泄露）[/bold green]"
        if report.isolation_verified
        else "[bold red]FAIL[/bold red]"
    )
    console.print(
        Panel(
            f"Alice 召回键：{escape(alice_keys)}\n"
            f"Bob   召回键：{escape(bob_keys)}\n"
            f"多用户隔离核验：{status_badge}",
            title="三层命名空间隔离审计结果",
            border_style="green" if report.isolation_verified else "red",
            box=box.SQUARE,
        )
    )


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并运行 Lab 07 双层记忆研发助理演示。"""
    parser = argparse.ArgumentParser(
        prog="lab-07-memory-assistant",
        description="Lab 07：LangGraph 1.3 双模 Checkpointer + Memory Store 跨线程记忆终端演示",
    )
    parser.add_argument(
        "--scenario",
        choices=("cross-thread", "isolation"),
        default="cross-thread",
        help="内置长期记忆演示场景（默认 cross-thread）",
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

    if scenario == "cross-thread":
        report = run_cross_thread_demo(tier=tier, settings=settings)
        _render_cross_thread(console, settings, model_name, report)
    else:
        iso_report = run_isolation_demo(tier=tier, settings=settings)
        _render_isolation(console, settings, model_name, iso_report)


if __name__ == "__main__":
    main()
