"""OpsPilot 综合实战命令行入口（opspilot-cli / opspilot-serve / opspilot-eval）。

Ticket 1 交付领域底座端到端探活模式（`--mode probe`），经 Rich 渲染双模友好且强制脱敏
的诊断报告；后续工单将依次接入 3 条完整多智能体剧本交互、FastAPI 两段式 SSE 网关与
四维自动化评测门禁。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
import warnings
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from langchain_learning import (
    DeterministicEmbeddings,
    LocalLexicalReranker,
    Settings,
    get_settings,
    redact_text,
)
from opspilot.runtime import run_foundation_probe
from opspilot.schemas import RuntimeProbeReport

_DRIVE_SCHEME_RE = re.compile(r"has scheme '[A-Za-z]'")


def _sanitize_display_text(text: str, *, settings: Settings) -> str:
    """在终端展示前脱敏凭据，并将本机仓库绝对路径与盘符方案归一化为安全占位符。"""
    repo_root = Path(__file__).resolve().parents[3]
    normalized = text.replace(str(repo_root), "<repo>").replace(
        str(repo_root).replace("\\", "\\\\"), "<repo>"
    )
    normalized = _DRIVE_SCHEME_RE.sub("has scheme '<drive>'", normalized)
    return redact_text(normalized, settings=settings)


# region opspilot-probe-cli
def _render_probe_report(report: RuntimeProbeReport, *, settings: Settings, offline: bool) -> None:
    """使用 Rich 渲染脱敏后的 OpsPilot 领域底座探活报表。"""
    console = Console(width=96)
    mode_label = "Offline (离线测试替身)" if offline else "Live (真实向量与精排)"
    safe_url = _sanitize_display_text(report.telemetry_url, settings=settings)
    safe_bare_err = _sanitize_display_text(report.bare_path_rejected_error, settings=settings)
    safe_illegal_err = _sanitize_display_text(report.illegal_action_rejected, settings=settings)

    console.print(
        Panel.fit(
            f"[bold cyan]OpsPilot 领域底座端到端自检[/bold cyan]\n"
            f"运行模式：{mode_label} | 集合：{report.collection_name}\n"
            f"双模后端：Checkpointer/Store={report.storage_backend} | "
            f"Milvus={report.milvus_backend} | Cache={report.cache_backend}",
            border_style="cyan",
        )
    )

    summary = Table(title="底座核心不变量核验", show_lines=True, expand=True)
    summary.add_column("核验项", style="bold", width=24)
    summary.add_column("实测结果", style="white")
    summary.add_row(
        "运维语料幂等入库",
        f"{report.indexed_doc_count} 篇结构化语料 -> {report.indexed_chunk_count} 个分块",
    )
    summary.add_row(
        "混合检索 + 二阶段精排",
        "\n".join(report.top_search_citations) or "(无命中)",
    )
    summary.add_row(
        "双传输 MCP 工具发现",
        f"{len(report.discovered_tools)} 个异步工具（{safe_url}）\n"
        + ", ".join(report.discovered_tools),
    )
    summary.add_row(
        "裸路径 stdio 安全拦截",
        f"[green]PASS[/green] {safe_bare_err}",
    )
    summary.add_row(
        "越权动作白名单拦截",
        f"[green]PASS[/green] {safe_illegal_err}",
    )
    summary.add_row(
        "幂等重放与健康翻转",
        f"首次执行={report.first_execution_count} 次 | "
        f"同键重放={report.replay_execution_count} 次"
        f"（deduplicated={report.replay_deduplicated}）\n"
        f"payment-gateway 健康态：[bold red]{report.before_health}[/bold red] -> "
        f"[bold green]{report.after_health}[/bold green]",
    )
    console.print(summary)


def main(argv: list[str] | None = None) -> None:
    """OpsPilot 主 CLI 入口（支持 `--mode probe` 底座探活）。"""
    warnings.filterwarnings("ignore", category=UserWarning, module=r"dashscope")
    for logger_name in ("fastmcp", "fastmcp.server", "mcp", "httpx"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="opspilot-cli",
        description="OpsPilot 企业级研发故障应急与变更审批多智能体平台 CLI",
    )
    parser.add_argument(
        "--mode",
        choices=("probe",),
        default="probe",
        help="运行模式（当前阶段支持 probe 领域底座与双 MCP 闭环探活）",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="强制使用离线测试替身（DeterministicEmbeddings + LocalLexicalReranker）零外网运行",
    )
    parser.add_argument(
        "--telemetry-url",
        default=None,
        help="可选覆写外部预启的 telemetry-mcp Streamable HTTP 地址",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="可选覆盖本次探活使用的本地隔离数据目录",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    if args.offline:
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=3)
    else:
        embeddings = None
        reranker = None

    ops_db = (args.data_dir / "ops_state.sqlite") if args.data_dir else None
    milvus_db = (args.data_dir / "ops_milvus.db") if args.data_dir else None
    ckpt_db = (args.data_dir / "checkpoints.sqlite") if args.data_dir else None
    store_db = (args.data_dir / "store.sqlite") if args.data_dir else None

    report = asyncio.run(
        run_foundation_probe(
            settings=settings,
            embeddings=embeddings,
            reranker=reranker,
            ops_db_path=ops_db,
            milvus_db_path=milvus_db,
            checkpoint_db_path=ckpt_db,
            store_db_path=store_db,
            telemetry_url=args.telemetry_url,
            reset_ops_db=args.telemetry_url is None,
        )
    )
    _render_probe_report(report, settings=settings, offline=args.offline)


def serve_main(argv: list[str] | None = None) -> None:
    """FastAPI 两段式 SSE 网关与内嵌 Web 控制台启动入口（将在工单 #41 完整交付）。"""
    _ = argv
    print("OpsPilot 服务化网关入口（opspilot-serve）已注册，完整实现将在工单 #41 落地。")


def eval_main(argv: list[str] | None = None) -> None:
    """OpsPilot 四维自动化评测与 CI 门禁入口（将在工单 #42 完整交付）。"""
    _ = argv
    print("OpsPilot 四维自动化评测入口（opspilot-eval）已注册，完整实现将在工单 #42 落地。")


# endregion opspilot-probe-cli

if __name__ == "__main__":
    main()
