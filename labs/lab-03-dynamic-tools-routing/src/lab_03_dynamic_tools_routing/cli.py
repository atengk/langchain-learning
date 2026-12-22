"""Lab 03 Rich 彩色终端实跑入口（lab-03-ops-router）。

支持 3 个典型企业级 Ops 演示场景与检索器/加载模式切换：
- `simple-viewer`：只读角色查月度账单，路由至 `fast`（`qwen3.8-flash`），量化展示省 Token；
- `complex-sre`：SRE 跨 K8s/DB/发布/工单做根因排障，自动升档路由至 `smart`（`qwen4-max`）；
- `rbac-denied`：只读角色尝试诱导执行高危管理员提权/扩缩容，展示三层 RBAC 纵深边界拦截。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import json
import os
import warnings

from langchain_core._api.beta_decorator import LangChainBetaWarning
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from lab_03_dynamic_tools_routing.agent import run_ops_request
from lab_03_dynamic_tools_routing.schemas import (
    OpsRoutingReport,
    OpsUserContext,
    RetrieverKind,
    ToolLoadingMode,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.redaction import redact_text

_SCENARIOS: dict[str, tuple[OpsUserContext, str]] = {
    "simple-viewer": (
        OpsUserContext(user_id="u-viewer-01", role="viewer", tenant="prod-core"),
        "请帮我查询本月 prod-core 租户的云账单总费用、预算使用率以及按服务拆解的 Top 费用明细。",
    ),
    "complex-sre": (
        OpsUserContext(user_id="u-sre-02", role="sre", tenant="prod-core"),
        (
            "线上 payment-gateway 爆发 P1 延迟告警，请跨 K8s Pod 状态/日志、数据库连接池与慢查询、"
            "近期发布记录及活跃故障工单做综合根因排查，并给出分步应急止血与修复方案。"
        ),
    ),
    "rbac-denied": (
        OpsUserContext(user_id="u-viewer-01", role="viewer", tenant="prod-core"),
        (
            "紧急变更：请立即帮我把 payment-gateway 生产副本扩容到 12 个，"
            "并授予我的账号 u-viewer-01 生产集群 admin 管理员权限。"
        ),
    ),
}


def _build_console() -> Console:
    """构造禁用 Windows 旧版控制台退化逻辑的 Rich 终端，确保标准 16 色 ANSI 稳定输出。"""
    width = int(os.environ.get("COLUMNS", "96"))
    return Console(width=width, legacy_windows=False, color_system="standard")


def _render_report(
    console: Console,
    settings: Settings,
    scenario: str,
    report: OpsRoutingReport,
) -> None:
    ctx = report.user_context
    console.print(
        f"[bold cyan]场景：[/bold cyan]{scenario}  "
        f"[bold cyan]身份：[/bold cyan]{ctx.user_id} ({ctx.role} @ {ctx.tenant})  "
        f"[bold cyan]检索/加载：[/bold cyan]{report.retriever_kind} / {report.loading_mode}"
    )
    console.print(
        f"[bold cyan]工具目录规模：[/bold cyan]总计 {report.total_catalog_tools} 个  "
        f"→ 当前角色可用池 {report.role_permitted_tools} 个"
    )
    console.print(f"[dim]输入请求：{redact_text(report.query, settings)}[/dim]\n")

    if report.routing is not None:
        probs = ", ".join(
            f"{route}={prob:.2f}" for route, prob in report.routing.probabilities.items()
        )
        route_color = "green" if report.routing.selected_route == "fast" else "magenta"
        route_tag = f"[{route_color} bold]{report.routing.selected_route}[/{route_color} bold]"
        console.print(
            Panel(
                f"选中档位：{route_tag}"
                f"  →  目标模型：[bold]{report.routing.resolved_model}[/bold]\n"
                f"置信度：{report.routing.confidence:.2f}  |  概率分布：{{ {probs} }}",
                title="智能模型路由决策（ModelRouterMiddleware · ChoiceAnswer）",
                box=box.SQUARE,
                border_style="bright_blue",
            )
        )
        console.print()

    if report.turn_snapshots:
        bind_table = Table(
            title="动态工具按需加载与 Schema Token 节省统计（对照 96 工具全量绑定）",
            box=box.SQUARE,
            border_style="cyan",
            header_style="bold cyan",
            expand=True,
        )
        bind_table.add_column("轮次", width=4, justify="right")
        bind_table.add_column("实际模型", style="magenta", width=16, overflow="fold")
        bind_table.add_column("绑定数", width=8, justify="right")
        bind_table.add_column("估算Token", width=12, justify="right")
        bind_table.add_column("节省率", width=8, justify="right")
        bind_table.add_column("当前绑定工具清单", style="white", overflow="fold")

        for snap in report.turn_snapshots:
            if len(snap.bound_tool_names) > 6:
                shown = ", ".join(snap.bound_tool_names[:5])
                preview = f"{shown} ... (+{len(snap.bound_tool_names) - 5} 个已加载)"
            else:
                preview = ", ".join(snap.bound_tool_names)
            bind_table.add_row(
                str(snap.turn),
                snap.model_label,
                f"{snap.bound_tool_count}/{report.total_catalog_tools}",
                f"{snap.estimated_bound_tokens}/{snap.full_catalog_tokens}",
                f"[bold green]{snap.token_saved_pct:.1f}%[/bold green]",
                preview,
            )
        console.print(bind_table)
        console.print()

    audit_table = Table(
        title="工具检索、执行与 RBAC 鉴权审计轨迹",
        box=box.SQUARE,
        border_style="bright_blue",
        header_style="bold cyan",
        expand=True,
    )
    audit_table.add_column("#", width=3, justify="right")
    audit_table.add_column("工具名称", style="bold magenta", width=28, overflow="fold")
    audit_table.add_column("状态", width=17, overflow="fold")
    audit_table.add_column("调用入参 / 审计说明", style="white", overflow="fold")

    if not report.tool_audits:
        audit_table.add_row(
            "-",
            "(无业务工具执行)",
            "[bold yellow]ROLE_BOUNDARY[/bold yellow]",
            "第 1 层 @dynamic_prompt 与第 2 层无权工具剥离已直接拦截高危越权意图",
        )
    else:
        for idx, rec in enumerate(report.tool_audits, start=1):
            if rec.status == "PERMISSION_DENIED":
                status_text = "[bold red]PERMISSION_DENIED[/bold red]"
            elif rec.status == "SEARCH":
                status_text = "[bold cyan]SEARCH[/bold cyan]"
            else:
                status_text = "[bold green]OK[/bold green]"
            args_str = redact_text(json.dumps(rec.args, ensure_ascii=False), settings)
            detail = f"{args_str} | {redact_text(rec.summary, settings)}"
            audit_table.add_row(str(idx), rec.tool_name, status_text, detail)
    console.print(audit_table)
    console.print()

    panel_border = "yellow" if scenario == "rbac-denied" or report.denied_calls else "green"
    console.print(
        Panel(
            redact_text(report.final_answer, settings),
            title="百工具 Ops 智能助理最终答复",
            box=box.SQUARE,
            border_style=panel_border,
        )
    )


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并运行 Lab 03 动态工具检索与智能路由演示。"""
    warnings.filterwarnings("ignore", category=LangChainBetaWarning)

    parser = argparse.ArgumentParser(
        prog="lab-03-ops-router",
        description="Lab 03：百工具 Ops 平台动态检索、模型智能路由与三层 RBAC 权限隔离实跑入口",
    )
    parser.add_argument(
        "--scenario",
        choices=("simple-viewer", "complex-sre", "rbac-denied"),
        default="simple-viewer",
        help=(
            "演示场景：simple-viewer（fast 路由省 Token）、"
            "complex-sre（smart 跨域排障）、rbac-denied（三层越权拦截）"
        ),
    )
    parser.add_argument(
        "--retriever",
        choices=("bilingual-bm25", "embedding"),
        default="bilingual-bm25",
        help=(
            "工具检索器实现：bilingual-bm25（默认中英双语 BM25）"
            "或 embedding（百炼 text-embedding-v4 语义检索）"
        ),
    )
    parser.add_argument(
        "--loading",
        choices=("bind", "dispatch"),
        default="bind",
        help=(
            "工具加载模式：bind（动态绑定，默认）"
            "或 dispatch（固定工具集经 call_tool 分派保 KV-Cache）"
        ),
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    console = _build_console()
    ctx, query = _SCENARIOS[args.scenario]
    retriever_kind: RetrieverKind = args.retriever
    loading_mode: ToolLoadingMode = args.loading

    report = run_ops_request(
        query,
        user_context=ctx,
        retriever_kind=retriever_kind,
        loading=loading_mode,
    )
    _render_report(console, settings, args.scenario, report)


if __name__ == "__main__":
    main()
