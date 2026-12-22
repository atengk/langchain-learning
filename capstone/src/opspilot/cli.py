"""OpsPilot 综合实战命令行入口（opspilot-cli / opspilot-serve / opspilot-eval）。

支持：
- `--mode probe`（工单 #38）：领域底座、Milvus 混合精排与双传输 MCP 闭环探活；
- `--mode plan`（工单 #39）：5 节点主图 + Send 双并行隔离专家子图 + 应急方案规划；
- `opspilot-serve` 与 `opspilot-eval` 将分别在工单 #41、#42 完整交付。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
import warnings
from pathlib import Path
from typing import Literal

from langchain_core.messages import AIMessage
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from langchain_learning import (
    DeterministicEmbeddings,
    LocalLexicalReranker,
    ScriptedToolChatModel,
    Settings,
    get_settings,
    redact_text,
)
from opspilot.graph import (
    IncidentPlanningReport,
    postmortem_memory_namespace,
    run_incident_planning,
)
from opspilot.runtime import open_opspilot_runtime, run_foundation_probe
from opspilot.schemas import (
    IncidentAlert,
    RuntimeProbeReport,
    TelemetryFinding,
    TriageBrief,
)
from opspilot.subgraphs import RunbookGradeDecision, RunbookQueryRewrite

ScenarioName = Literal["standard-rollback", "replan-and-edit", "memory-and-escalate"]

BUILTIN_SCENARIOS: dict[ScenarioName, IncidentAlert] = {
    "standard-rollback": IncidentAlert(
        incident_id="INC-2026-0101",
        service="payment-gateway",
        alert_summary="payment-gateway 发布 v2.18.4 后 P99 飙升至 1920ms，报 ERR_PG_POOL_EXHAUSTED",
        severity="P0",
    ),
    "replan-and-edit": IncidentAlert(
        incident_id="INC-2026-0102",
        service="order-dispatch",
        alert_summary="order-dispatch 大促消费积压，报 ERR_QUEUE_LAG_HIGH，灰度组延迟达 980ms",
        severity="P1",
    ),
    "memory-and-escalate": IncidentAlert(
        incident_id="INC-2026-0103",
        service="inventory-service",
        alert_summary="inventory-service 出现未知跨机房时钟漂移与第三方证书错配告警",
        severity="P1",
    ),
}

_DRIVE_SCHEME_RE = re.compile(r"has scheme '[A-Za-z]'")


def _sanitize_display_text(text: str, *, settings: Settings) -> str:
    """在终端展示前脱敏凭据，并将本机仓库绝对路径与盘符方案归一化为安全占位符。"""
    repo_root = Path(__file__).resolve().parents[3]
    normalized = text.replace(str(repo_root), "<repo>").replace(
        str(repo_root).replace("\\", "\\\\"), "<repo>"
    )
    normalized = _DRIVE_SCHEME_RE.sub("has scheme '<drive>'", normalized)
    return redact_text(normalized, settings=settings)


def _build_offline_plan_models(
    scenario: ScenarioName,
    alert: IncidentAlert,
) -> tuple[
    ScriptedToolChatModel,
    ScriptedToolChatModel,
    ScriptedToolChatModel,
    ScriptedToolChatModel,
]:
    """为 `--mode plan --offline` 构造覆盖 3 条内置剧本的确定性离线测试替身。"""
    if scenario == "standard-rollback":
        triage_model = ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                TriageBrief(
                    incident_id=alert.incident_id,
                    service=alert.service,
                    severity=alert.severity,
                    suspected_domain="database-connection-pool",
                    recalled_postmortems=[],
                    investigation_focus=[
                        "核查近期发布版本与错误日志",
                        "匹配连接池耗尽回滚 Runbook",
                    ],
                )
            ],
        )
        telemetry_model = ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "telemetry_get_service_health",
                            "args": {"service": "payment-gateway"},
                            "id": "offline_h1",
                            "type": "tool_call",
                        },
                        {
                            "name": "telemetry_query_error_logs",
                            "args": {"service": "payment-gateway", "limit": 3},
                            "id": "offline_l1",
                            "type": "tool_call",
                        },
                    ],
                ),
                AIMessage(content="遥测核实 payment-gateway v2.18.4 状态 critical，P99=1920ms。"),
            ],
            structured_responses=[
                TelemetryFinding(
                    service="payment-gateway",
                    health_status="critical",
                    p99_latency_ms=1920,
                    error_rate_pct=14.8,
                    active_version="v2.18.4",
                    recent_deployment="v2.18.4",
                    key_errors=["ERR_PG_POOL_EXHAUSTED"],
                    summary="上线 v2.18.4 后连接池耗尽，P99 延迟 1920ms，错误率 14.8%。",
                )
            ],
        )
        runbook_model = ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                RunbookGradeDecision(
                    relevant=True,
                    confidence=0.95,
                    gap_note="",
                    recommended_action="rollback_release",
                    key_steps=["优先执行 rollback_release 回滚至稳定版本 v2.18.3"],
                    summary="命中支付网关连接池耗尽应急手册，建议回滚至 v2.18.3。",
                )
            ],
        )
        planner_model = ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                {
                    "action": "rollback_release",
                    "params": {"target_version": "v2.18.3"},
                    "risk_level": "high",
                    "requires_execution": True,
                    "rationale": "结合遥测 v2.18.4 连接池耗尽与 Runbook，首选回滚稳定版 v2.18.3。",
                    "rollback_steps": ["若回滚后指标未收敛，立即保留现场并升级支付核心主值班人"],
                }
            ],
        )
        return triage_model, telemetry_model, runbook_model, planner_model

    if scenario == "replan-and-edit":
        triage_model = ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                TriageBrief(
                    incident_id=alert.incident_id,
                    service=alert.service,
                    severity=alert.severity,
                    suspected_domain="queue-consumer-lag",
                    recalled_postmortems=[],
                    investigation_focus=["核查消费积压日志与灰度占比", "检索渐进扩缩容 Runbook"],
                )
            ],
        )
        telemetry_model = ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "telemetry_get_service_health",
                            "args": {"service": "order-dispatch"},
                            "id": "offline_h2",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(content="order-dispatch 状态 degraded，灰度 40%，P99=980ms。"),
            ],
            structured_responses=[
                TelemetryFinding(
                    service="order-dispatch",
                    health_status="degraded",
                    p99_latency_ms=980,
                    error_rate_pct=4.6,
                    active_version="v4.5.2",
                    recent_deployment="v4.5.2",
                    key_errors=["ERR_QUEUE_LAG_HIGH"],
                    summary="大促流量叠加 40% 灰度导致消费积压，状态 degraded。",
                )
            ],
        )
        runbook_model = ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                RunbookGradeDecision(
                    relevant=True,
                    confidence=0.91,
                    gap_note="",
                    recommended_action="scale_replicas",
                    key_steps=["平滑扩容至 8 副本并将灰度收敛至 20%"],
                    summary="命中订单调度大促积压手册，建议执行 scale_replicas。",
                )
            ],
        )
        planner_model = ScriptedToolChatModel.from_messages(
            [],
            structured_responses=[
                {
                    "action": "scale_replicas",
                    "params": {"replicas": 8, "canary_percent": 20},
                    "risk_level": "medium",
                    "requires_execution": True,
                    "rationale": "按大促渐进扩容规范调整至 8 副本并收敛灰度至 20%。",
                    "rollback_steps": ["若下游库存连接告急，立即执行 drain_canary 摘除灰度"],
                }
            ],
        )
        return triage_model, telemetry_model, runbook_model, planner_model

    # memory-and-escalate（低置信只读升级演示）
    triage_model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            TriageBrief(
                incident_id=alert.incident_id,
                service=alert.service,
                severity=alert.severity,
                suspected_domain="unknown-clock-and-cert",
                recalled_postmortems=[],
                investigation_focus=["核查库存服务健康", "确认是否存在对应 Runbook"],
            )
        ],
    )
    telemetry_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "telemetry_get_service_health",
                        "args": {"service": "inventory-service"},
                        "id": "offline_h3",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="inventory-service 呈 degraded，无新版本代码变更。"),
        ],
        structured_responses=[
            TelemetryFinding(
                service="inventory-service",
                health_status="degraded",
                p99_latency_ms=640,
                error_rate_pct=2.1,
                active_version="v1.9.1",
                recent_deployment="v1.9.1",
                key_errors=["ERR_UNKNOWN_CLOCK_DRIFT"],
                summary="出现未收录的时钟漂移与证书异常，无代码变更。",
            )
        ],
    )
    runbook_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=RunbookGradeDecision(
                    relevant=False,
                    confidence=0.22,
                    gap_note="Runbook 未收录跨机房时钟漂移处理方案",
                    recommended_action=None,
                    key_steps=[],
                    summary="未命中权威自动处置手册。",
                ).model_dump_json()
            ),
            AIMessage(
                content=RunbookQueryRewrite(
                    rewritten_query="inventory-service 未知异常升级准则",
                    reason="二次核验升级规范",
                ).model_dump_json()
            ),
            AIMessage(
                content=RunbookGradeDecision(
                    relevant=False,
                    confidence=0.25,
                    gap_note="按规范严禁猜测性变更",
                    recommended_action=None,
                    key_steps=[],
                    summary="证据不足，须转交人工只读升级。",
                ).model_dump_json()
            ),
        ]
    )
    planner_model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            {
                "action": None,
                "params": {},
                "risk_level": "medium",
                "requires_execution": False,
                "rationale": "证据不足且属未知外部异常，转交人工只读升级排查。",
                "rollback_steps": [],
            }
        ],
    )
    return triage_model, telemetry_model, runbook_model, planner_model


# region opspilot-probe-cli
def _resolve_local_data_paths(
    data_dir: Path | None,
) -> tuple[Path | None, Path | None, Path | None, Path | None]:
    """统一将可选 `--data-dir` 拆解为 4 个本地隔离存储路径，避免多模式重复拼接。"""
    if data_dir is None:
        return None, None, None, None
    return (
        data_dir / "ops_state.sqlite",
        data_dir / "ops_milvus.db",
        data_dir / "checkpoints.sqlite",
        data_dir / "store.sqlite",
    )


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
    summary.add_column("实测结果", style="white", overflow="fold")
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


def _render_planning_report(
    report: IncidentPlanningReport,
    *,
    settings: Settings,
    offline: bool,
) -> None:
    """使用 Rich 渲染 5 节点主图并行排查与应急方案规划结果。"""
    console = Console(width=96)
    mode_label = "Offline (离线测试替身)" if offline else "Live (阿里云百炼 fast+smart)"
    console.print(
        Panel.fit(
            f"[bold cyan]OpsPilot 并行排障与应急规划（{report.alert.incident_id}）[/bold cyan]\n"
            f"运行模式：{mode_label} | 服务：{report.alert.service}（{report.alert.severity}）\n"
            f"当前终态：{report.status} | 方案幂等键：{report.plan.idempotency_key}",
            border_style="cyan",
        )
    )

    table = Table(title="5 节点主干与双并行隔离专家子图输出", show_lines=True, expand=True)
    table.add_column("阶段 / 子图", style="bold", width=22)
    table.add_column("结构化归并结论", style="white", overflow="fold")
    table.add_row(
        "01 分诊与长期记忆",
        f"故障域：{report.triage.suspected_domain}\n"
        f"历史回忆：{', '.join(report.triage.recalled_postmortems) or '（无匹配历史复盘）'}\n"
        f"重点清单：{'；'.join(report.triage.investigation_focus)}",
    )
    table.add_row(
        "02A 遥测调查子图\n(MCP + Middleware)",
        f"健康态：{report.telemetry.health_status} | 版本：{report.telemetry.active_version} | "
        f"P99={report.telemetry.p99_latency_ms}ms | 错误率={report.telemetry.error_rate_pct}%\n"
        f"错误码：{', '.join(report.telemetry.key_errors) or '无'}\n"
        f"{_sanitize_display_text(report.telemetry.summary, settings=settings)}",
    )
    citations_text = "\n".join(
        f"- {c.format_ref()} (score={c.score})" for c in report.runbook.citations
    )
    table.add_row(
        "02B 处置手册子图\n(Milvus + 自反思)",
        f"grounded={report.runbook.grounded} | confidence={report.runbook.confidence:.2f} | "
        f"建议动作={report.runbook.recommended_action or '只读升级'}\n"
        f"{citations_text or '（无高相关引用，禁止猜测变更）'}\n"
        f"{_sanitize_display_text(report.runbook.summary, settings=settings)}",
    )
    params_text = json.dumps(report.plan.params, ensure_ascii=False)
    table.add_row(
        "03 应急方案规划\n(smart 档位)",
        f"版本：v{report.plan.plan_version} | "
        f"requires_execution={report.plan.requires_execution} | "
        f"风险：{report.plan.risk_level}\n"
        f"动作：{report.plan.action or 'None (escalate_only)'} | 参数：{params_text}\n"
        f"依据：{_sanitize_display_text(report.plan.rationale, settings=settings)}",
    )
    stages_flow = " -> ".join(
        f"{ev.get('stage')}({ev.get('percent')}%)" for ev in report.custom_events
    )
    table.add_row("流式进度轨迹", stages_flow or "（无事件）")
    console.print(table)


async def _run_plan_cli(
    *,
    scenario: ScenarioName,
    settings: Settings,
    offline: bool,
    telemetry_url: str | None,
    data_dir: Path | None,
) -> IncidentPlanningReport:
    alert = BUILTIN_SCENARIOS[scenario]
    embeddings = DeterministicEmbeddings(dimensions=64) if offline else None
    reranker = LocalLexicalReranker(top_n=3) if offline else None
    ops_db, milvus_db, ckpt_db, store_db = _resolve_local_data_paths(data_dir)

    async with open_opspilot_runtime(
        settings=settings,
        embeddings=embeddings,
        reranker=reranker,
        ops_db_path=ops_db,
        milvus_db_path=milvus_db,
        checkpoint_db_path=ckpt_db,
        store_db_path=store_db,
        telemetry_url=telemetry_url,
        reset_ops_db=telemetry_url is None,
    ) as runtime:
        # 预置一条对应服务的历史成功复盘以实证分诊节点跨线程语义回忆
        if scenario == "standard-rollback":
            await runtime.store.aput(
                postmortem_memory_namespace("payment-gateway"),
                "PM-PAY-2026-01",
                {
                    "incident_id": "PM-PAY-2026-01",
                    "service": "payment-gateway",
                    "text": (
                        "payment-gateway 发版引发 ERR_PG_POOL_EXHAUSTED 连接池耗尽，"
                        "首选 rollback_release 回滚稳定基线版本"
                    ),
                },
            )

        if offline:
            triage_m, tele_m, rb_m, plan_m = _build_offline_plan_models(scenario, alert)
        else:
            triage_m = tele_m = rb_m = plan_m = None

        return await run_incident_planning(
            alert=alert,
            runtime=runtime,
            triage_model=triage_m,
            telemetry_model=tele_m,
            runbook_model=rb_m,
            planner_model=plan_m,
        )


def main(argv: list[str] | None = None) -> None:
    """OpsPilot 主 CLI 入口（支持 `--mode probe` 底座探活与 `--mode plan` 并行排障规划）。"""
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
        choices=("probe", "plan"),
        default="probe",
        help="运行模式：probe（底座探活）或 plan（5 节点主图并行排障与规划）",
    )
    parser.add_argument(
        "--scenario",
        choices=tuple(BUILTIN_SCENARIOS),
        default="standard-rollback",
        help="内置故障演练剧本（默认 standard-rollback）",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="强制使用离线测试替身零外网运行",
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
        help="可选覆盖本次运行使用的本地隔离数据目录",
    )
    args = parser.parse_args(argv)
    settings = get_settings()

    if args.mode == "plan":
        plan_report = asyncio.run(
            _run_plan_cli(
                scenario=args.scenario,
                settings=settings,
                offline=args.offline,
                telemetry_url=args.telemetry_url,
                data_dir=args.data_dir,
            )
        )
        _render_planning_report(plan_report, settings=settings, offline=args.offline)
        return

    embeddings = DeterministicEmbeddings(dimensions=64) if args.offline else None
    reranker = LocalLexicalReranker(top_n=3) if args.offline else None
    ops_db, milvus_db, ckpt_db, store_db = _resolve_local_data_paths(args.data_dir)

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
