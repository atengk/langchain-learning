"""Lab 08 命令行实跑入口（lab-08-hybrid-rag）。

展示多版本 API 与架构规范问答的两大核心实证：
1. `compare`：锁定 `api_version == "v2"` 对照纯稠密 vs 混合 RRF 粗排，
   呈现百炼二阶段精排位次跃迁与溯源回答；
2. `version-filter`：对照无过滤（暴露 v1 废弃条款污染）vs `api_version == "v2"`
   标量过滤（零污染）及纯净 v2 回答。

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

from lab_08_hybrid_rag_rerank.ingestion import index_api_knowledge_base
from lab_08_hybrid_rag_rerank.pipeline import (
    DEFAULT_COLLECTION_SUFFIX,
    DEFAULT_IDENTIFIER_BOOST,
    compare_retrieval_modes,
    run_hybrid_rag,
)
from lab_08_hybrid_rag_rerank.schemas import HybridRAGResult, ModeComparisonReport
from langchain_learning import (
    BilingualSparseEncoder,
    MilvusSearchHit,
    MilvusVectorKnowledgeBase,
    get_embeddings,
    get_settings,
    open_milvus_client,
    redact_text,
)

SCENARIO_QUERIES: dict[str, str] = {
    "compare": (
        "排查 ERR_IDEMPOTENCY_4092 冲突与 X-Idempotency-Key 缓存键规范，"
        "以及 rate_limit.burst_window_ms 如何联动保护写接口？"
    ),
    "version-filter": (
        "收到限流错误码 ERR_QUOTA_4291 时，客户端应按什么策略重试？是否需要携带幂等头？"
    ),
}


def _configure_stdio_utf8() -> None:
    """确保 Windows 管道与终端输出始终使用 UTF-8，避免中文乱码。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _quiet_milvus_lite_grpc_noise() -> None:
    """静默 milvus-lite 进程内 gRPC 与 dashscope 网关提示杂讯，保持终端输出清爽。"""
    logging.getLogger("grpc._server").setLevel(logging.CRITICAL)
    warnings.filterwarnings("ignore", message="no workspace configured", category=UserWarning)


def _format_ref(doc_id: str, section: str, max_len: int = 34) -> str:
    ref = f"{doc_id}#{section}"
    return ref if len(ref) <= max_len else f"{ref[: max_len - 3]}..."


def _format_hit_ref(hit: MilvusSearchHit | None, max_len: int) -> str:
    if hit is None:
        return "-"
    return _format_ref(
        str(hit.metadata.get("doc_id", "")),
        str(hit.metadata.get("section", "")),
        max_len,
    )


def _format_delta(delta: int) -> str:
    if delta > 0:
        return f"[green]+{delta} ↑[/green]"
    if delta < 0:
        return f"[yellow]{delta} ↓[/yellow]"
    return "[dim]0 -[/dim]"


def _render_rerank_and_answer(console: Console, result: HybridRAGResult) -> None:
    """渲染二阶段精排位次跃迁表与带溯源引用的最终结论面板。"""
    rerank_table = Table(
        title=f"二阶段精排位次跃迁（{result.rerank_backend} · Top-{len(result.rerank_shifts)}）",
        show_lines=False,
        expand=True,
    )
    rerank_table.add_column("精排#", justify="center", width=6)
    rerank_table.add_column("粗排#", justify="center", width=6)
    rerank_table.add_column("跃迁", justify="center", width=7)
    rerank_table.add_column("证据出处 \\[doc_id#section]", ratio=3)
    rerank_table.add_column("RRF分", justify="right", width=7)
    rerank_table.add_column("精排分", justify="right", width=7)

    for s in result.rerank_shifts:
        rerank_table.add_row(
            f"[bold cyan]#{s.rerank_rank}[/bold cyan]",
            f"#{s.coarse_rank}",
            _format_delta(s.rank_delta),
            escape(_format_ref(s.doc_id, s.section, max_len=44)),
            f"{s.coarse_score:.4f}",
            f"[bold green]{s.rerank_score:.4f}[/bold green]",
        )
    console.print(rerank_table)

    citations_str = "  ".join(f"[{c}]" for c in result.answer.citations) or "（无）"
    summary_text = escape(redact_text(result.answer.summary))
    safe_citations = escape(redact_text(citations_str))
    body = f"{summary_text}\n\n[bold cyan]溯源引用：[/bold cyan]{safe_citations}"
    console.print(
        Panel(
            body,
            title=f"结构化溯源结论（api_version={result.answer.api_version}）",
            border_style="green",
        )
    )


def _render_compare_scenario(console: Console, result: HybridRAGResult) -> None:
    """渲染 compare 场景：纯稠密 vs 混合 RRF 粗排对照 + 精排跃迁 + 溯源回答。"""
    cmp = result.comparison
    header = (
        f"[bold]查询：[/bold]{escape(result.query)}\n"
        f"[bold]集合：[/bold]{escape(result.collection_name)}"
        f"（{result.indexed_chunk_count} 分块）  "
        f"[bold]标量过滤：[/bold]{escape(cmp.filter_expr or '无')}  "
        f"[bold]重排器：[/bold]{escape(result.rerank_backend)}"
    )
    console.print(
        Panel(header, title="Lab 08 · 混合检索（RRF）与二阶段精排对照", border_style="cyan")
    )

    cmp_table = Table(
        title="粗排 Top-5 对照：纯稠密 (COSINE) vs 混合检索 (Dense + Sparse RRF)",
        show_lines=False,
        expand=True,
    )
    cmp_table.add_column("#", justify="center", width=4)
    cmp_table.add_column("纯稠密召回 \\[doc_id#section]", ratio=2)
    cmp_table.add_column("余弦分", justify="right", width=7)
    cmp_table.add_column("混合 RRF 召回 \\[doc_id#section]", ratio=2)
    cmp_table.add_column("RRF分", justify="right", width=7)

    top_n = 5
    for idx in range(top_n):
        d_hit = cmp.dense_hits[idx] if idx < len(cmp.dense_hits) else None
        h_hit = cmp.hybrid_hits[idx] if idx < len(cmp.hybrid_hits) else None
        d_label = _format_hit_ref(d_hit, 31)
        h_label = _format_hit_ref(h_hit, 31)
        cmp_table.add_row(
            f"#{idx + 1}",
            escape(d_label),
            f"{d_hit.score:.4f}" if d_hit else "-",
            f"[cyan]{escape(h_label)}[/cyan]" if h_hit else "-",
            f"{h_hit.score:.4f}" if h_hit else "-",
        )
    console.print(cmp_table)
    _render_rerank_and_answer(console, result)


def _render_version_filter_scenario(
    console: Console,
    unfiltered: ModeComparisonReport,
    result: HybridRAGResult,
) -> None:
    """渲染 version-filter 场景：无过滤 v1 污染 vs api_version == 'v2' 零污染对照。"""
    target_ver = result.api_version or "all"
    v1_leaks = sum(1 for h in unfiltered.hybrid_hits[:5] if h.metadata.get("api_version") == "v1")
    filtered_v1_leaks = sum(
        1 for h in result.comparison.hybrid_hits[:5] if h.metadata.get("api_version") == "v1"
    )
    header = (
        f"[bold]查询：[/bold]{escape(result.query)}\n"
        f"[bold]集合：[/bold]{escape(result.collection_name)}"
        f"（{result.indexed_chunk_count} 分块）  "
        f"[bold]无过滤 Top-5 含 v1 废弃条款：[/bold][red]{v1_leaks} 条[/red] → "
        f"[bold]过滤 {escape(target_ver)} 后含 v1：[/bold][green]{filtered_v1_leaks} 条[/green]"
    )
    console.print(
        Panel(
            header,
            title=f"Lab 08 · 多版本标量过滤（api_version == '{escape(target_ver)}'）实证",
            border_style="cyan",
        )
    )

    vf_table = Table(
        title=(
            "标量过滤效果对照：无过滤混合检索 vs "
            f'api_version == "{escape(target_ver)}" 过滤混合检索'
        ),
        show_lines=False,
        expand=True,
    )
    vf_table.add_column("#", justify="center", width=4)
    vf_table.add_column("无过滤 Top-5（易混入废弃 v1）", ratio=2)
    vf_table.add_column("版本", justify="center", width=8)
    vf_table.add_column(f"标量过滤 {escape(target_ver)} Top-5", ratio=2)
    vf_table.add_column("版本", justify="center", width=6)

    for idx in range(5):
        u_hit = unfiltered.hybrid_hits[idx] if idx < len(unfiltered.hybrid_hits) else None
        f_hit = (
            result.comparison.hybrid_hits[idx] if idx < len(result.comparison.hybrid_hits) else None
        )
        u_ver = str(u_hit.metadata.get("api_version", "-")) if u_hit else "-"
        f_ver = str(f_hit.metadata.get("api_version", "-")) if f_hit else "-"
        u_badge = "[bold red]v1 废弃[/bold red]" if u_ver == "v1" else f"[green]{u_ver}[/green]"
        f_badge = (
            "[bold red]v1 废弃[/bold red]" if f_ver == "v1" else f"[bold green]{f_ver}[/bold green]"
        )
        u_label = _format_hit_ref(u_hit, 30)
        f_label = _format_hit_ref(f_hit, 30)
        vf_table.add_row(f"#{idx + 1}", escape(u_label), u_badge, escape(f_label), f_badge)

    console.print(vf_table)
    _render_rerank_and_answer(console, result)


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并运行 Lab 08 混合检索与二阶段精排演示。"""
    _configure_stdio_utf8()
    _quiet_milvus_lite_grpc_noise()

    parser = argparse.ArgumentParser(
        prog="lab-08-hybrid-rag",
        description="Lab 08：Milvus 标量过滤混合检索（RRF）与阿里云百炼二阶段精排实战",
    )
    parser.add_argument(
        "--scenario",
        choices=("compare", "version-filter"),
        default="compare",
        help=(
            "演示场景：compare（纯稠密 vs 混合 RRF + 精排跃迁）或 version-filter（v1/v2 过滤对照）"
        ),
    )
    parser.add_argument(
        "--api-version",
        default="v2",
        help="目标 API 版本标量过滤值（默认 v2，传 all 表示不过滤）",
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
        help="可选自定义工程问题（覆盖默认场景查询）",
    )
    args = parser.parse_args(argv)

    console = Console(width=96)
    query = args.query or SCENARIO_QUERIES[args.scenario]
    tier: Literal["fast", "smart"] = args.tier
    cfg = get_settings()

    if args.scenario == "version-filter":
        embeddings = get_embeddings(settings=cfg)
        with open_milvus_client(settings=cfg) as client:
            kb = MilvusVectorKnowledgeBase(
                client,
                collection_name=DEFAULT_COLLECTION_SUFFIX,
                embeddings=embeddings,
                sparse_encoder=BilingualSparseEncoder(identifier_boost=DEFAULT_IDENTIFIER_BOOST),
                settings=cfg,
            )
            indexed_ids = index_api_knowledge_base(kb, drop_old=True)
            unfiltered = compare_retrieval_modes(kb, query=query, api_version=None, top_k=8)
            result = run_hybrid_rag(
                query=query,
                api_version=args.api_version,
                coarse_top_k=8,
                rerank_top_n=3,
                tier=tier,
                settings=cfg,
                knowledge_base=kb,
                indexed_chunk_count=len(indexed_ids),
            )
        _render_version_filter_scenario(console, unfiltered, result)
        return

    result = run_hybrid_rag(
        query=query,
        api_version=args.api_version,
        coarse_top_k=8,
        rerank_top_n=3,
        tier=tier,
        collection_name=DEFAULT_COLLECTION_SUFFIX,
        drop_old=True,
        settings=cfg,
    )
    _render_compare_scenario(console, result)


if __name__ == "__main__":
    main()
