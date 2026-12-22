"""Lab 09 命令行实跑入口（lab-09-agentic-rag）。

展示零幻觉合规与故障手册问答的两大核心自反思路径：
1. `rewrite-hit`：口语化/多条件首轮提问经相关性评分、查询改写二次检索、确定性引用核验输出溯源回答；
2. `out-of-scope`：知识手册未覆盖的越界提问连续改写达 `max_rewrites=2` 后熔断进入诚实拒答。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import logging
import sys
import warnings
from typing import Literal

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from lab_09_agentic_rag.graph import run_agentic_rag
from lab_09_agentic_rag.schemas import AgenticRAGReport
from langchain_learning import redact_text

SCENARIO_QUERIES: dict[str, str] = {
    "rewrite-hit": (
        "大促晚上九点突发线上故障，能不能直接跳过例会紧急回退镜像？如果要改数据库或上热修呢？"
    ),
    "out-of-scope": "公司员工出差一线城市酒店每晚报销上限与机票舱位审批标准是多少？",
}


def _configure_stdio_utf8() -> None:
    """确保 Windows 管道与终端输出始终使用 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _quiet_runtime_noise() -> None:
    """静默 milvus-lite gRPC 与 dashscope 网关提示杂讯，确保终端实跑图整洁。"""
    logging.getLogger("grpc._server").setLevel(logging.CRITICAL)
    warnings.filterwarnings("ignore", message="no workspace configured", category=UserWarning)


def _render_report(console: Console, report: AgenticRAGReport, *, title_suffix: str) -> None:
    """以 Rich 面板与表格完整渲染自反思轨迹、相关性评分、确定性引用核验与最终结论。"""
    status_badge = (
        "[bold green]GROUNDED（核验通过）[/bold green]"
        if report.status == "grounded"
        else "[bold red]REFUSED（安全拒答熔断）[/bold red]"
    )
    header = (
        f"[bold]原始问题：[/bold]{escape(report.original_query)}\n"
        f"[bold]最终状态：[/bold]{status_badge}  "
        f"[bold]查询改写：[/bold]{report.rewrite_count}/{report.max_rewrites} 次  "
        f"[bold]引用核验重试：[/bold]{report.citation_retry_count} 次"
    )
    console.print(
        Panel(header, title=f"Lab 09 · 自反思 Agentic RAG（{title_suffix}）", border_style="cyan")
    )

    # 1. 状态机审计轨迹与查询演变表
    trace_table = Table(title="状态机执行与自反思审计轨迹", show_lines=False, expand=True)
    trace_table.add_column("步骤", justify="center", width=6)
    trace_table.add_column("节点流转与决策说明", ratio=4)
    for idx, step in enumerate(report.audit_trace, start=1):
        trace_table.add_row(f"#{idx}", escape(redact_text(step)))
    console.print(trace_table)

    # 2. 末轮候选证据相关性评分表
    if report.graded_evidence:
        grade_table = Table(
            title="末轮候选证据相关性评分（grade_documents）", show_lines=False, expand=True
        )
        grade_table.add_column("编号", justify="center", width=6)
        grade_table.add_column("判定", justify="center", width=8)
        grade_table.add_column("出处 \\[doc_id#section]", ratio=2, overflow="fold")
        grade_table.add_column("精排分", justify="right", width=7)
        grade_table.add_column("评分理由", ratio=3, overflow="fold")
        for item in report.graded_evidence:
            verdict = (
                "[bold green]通过[/bold green]" if item.relevant else "[dim red]过滤[/dim red]"
            )
            ref = f"{item.doc_id}#{item.section}"
            grade_table.add_row(
                f"[cyan]{escape(item.evidence_id)}[/cyan]",
                verdict,
                escape(ref),
                f"{item.rerank_score:.4f}",
                escape(item.grade_reason),
            )
        console.print(grade_table)

    # 3. 最终结果面板（带溯源引用或结构化拒答单）
    if report.status == "grounded":
        cite_lines = "\n".join(
            f"  [{e.evidence_id}] {e.doc_id}#{e.section}"
            f"（domain={e.domain}, rerank={e.rerank_score:.4f}）"
            for e in report.cited_evidence
        )
        body = (
            f"{escape(redact_text(report.answer))}\n\n"
            f"[bold green]确定性引用核验：[/bold green]PASSED（0 伪造引用，0 空引用）\n"
            f"[bold cyan]已核验出处清单：[/bold cyan]\n{escape(redact_text(cite_lines))}"
        )
        console.print(Panel(body, title="零幻觉溯源结论（status=grounded）", border_style="green"))
    else:
        queries_text = " → ".join(report.query_history)
        body = (
            f"{escape(redact_text(report.answer))}\n\n"
            f"[bold yellow]已尝试检索序列：[/bold yellow]{escape(redact_text(queries_text))}\n"
            f"[bold red]熔断原因：[/bold red]{escape(redact_text(report.refusal_reason))}\n"
            f"[bold cyan]人工升级建议：[/bold cyan]"
            f"{escape(redact_text(report.escalation_guidance))}"
        )
        console.print(Panel(body, title="结构化诚实拒答单（status=refused）", border_style="red"))


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并运行 Lab 09 自反思 Agentic RAG 实证。"""
    _configure_stdio_utf8()
    _quiet_runtime_noise()

    parser = argparse.ArgumentParser(
        prog="lab-09-agentic-rag",
        description="Lab 09：基于 LangGraph 6 节点自反思状态机的零幻觉合规与故障手册问答",
    )
    parser.add_argument(
        "--scenario",
        choices=("rewrite-hit", "out-of-scope"),
        default="rewrite-hit",
        help="演示场景：rewrite-hit（改写/核验命中）或 out-of-scope（越界提问上限熔断拒答）",
    )
    parser.add_argument(
        "--max-rewrites",
        type=int,
        default=2,
        help="允许的最大查询改写轮数（默认 2，超过后熔断拒答）",
    )
    parser.add_argument(
        "--tier",
        choices=("fast", "smart"),
        default="fast",
        help="对话模型档位（fast=qwen3.8-flash，smart=qwen4-max）",
    )
    parser.add_argument(
        "--query",
        default=None,
        help="可选自定义提问（覆盖默认场景问题）",
    )
    args = parser.parse_args(argv)
    if args.max_rewrites < 0:
        parser.error("--max-rewrites 不能为负数")

    console = Console(width=96)
    query = args.query or SCENARIO_QUERIES[args.scenario]
    tier: Literal["fast", "smart"] = args.tier

    report = run_agentic_rag(
        query=query,
        max_rewrites=args.max_rewrites,
        tier=tier,
    )
    _render_report(console, report, title_suffix=args.scenario)


if __name__ == "__main__":
    main()
