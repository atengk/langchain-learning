"""OpsPilot 综合实战命令行入口（opspilot-cli / opspilot-serve / opspilot-eval）。

支持三类完整运行入口与模式：
- `opspilot-cli --mode probe`：领域底座、Milvus 混合精排与双传输 MCP 闭环探活；
- `opspilot-cli --mode plan`：5 节点主图 + Send 双并行隔离专家子图 + 应急方案规划；
- `opspilot-cli --mode run`（默认，可选 `--trace-report`）：三态 HITL 审批熔断、双重幂等执行、
  防污染记忆闭环、Rich 实时流式交互终端与跨中断双隔离观测追踪审计；
- `opspilot-serve`：FastAPI 原生两段式 SSE 网关与零构建内嵌亮/暗双模 Web 控制台；
- `opspilot-eval`：6 用例四维自动化评测引擎与 `--min-pass-rate` CI 质量门禁。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import asyncio
import builtins
import json
import logging
import re
import sys
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from langgraph.errors import is_invalid_resume
from pydantic import ValidationError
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
from opspilot.evaluation import OpsPilotEvalReport, run_opspilot_eval_suite
from opspilot.gateway import create_opspilot_app
from opspilot.graph import (
    DecisionProvider,
    IncidentPlanningReport,
    IncidentWorkflowReport,
    approval_decision_schema_for_action,
    postmortem_memory_namespace,
    run_incident_planning,
    run_incident_workflow,
)
from opspilot.observability import TraceAuditSummary, summarize_captured_traces
from opspilot.runtime import OpsPilotRuntime, open_opspilot_runtime, run_foundation_probe
from opspilot.scenarios import (
    BUILTIN_SCENARIOS,
    ScenarioName,
    build_offline_scenario_models,
)
from opspilot.schemas import (
    ACTION_ALLOWED_PARAM_KEYS,
    ApprovalDecision,
    RuntimeProbeReport,
)

ApprovalMode = Literal["scripted", "auto-approve", "interactive", "abort-fuse"]
_build_offline_models = build_offline_scenario_models

_DRIVE_SCHEME_RE = re.compile(r"has scheme '[A-Za-z]'")


def _sanitize_display_text(text: str, *, settings: Settings) -> str:
    """在终端展示前脱敏凭据，并将本机仓库绝对路径与盘符方案归一化为安全占位符。"""
    repo_root = Path(__file__).resolve().parents[3]
    normalized = text.replace(str(repo_root), "<repo>").replace(
        str(repo_root).replace("\\", "\\\\"), "<repo>"
    )
    normalized = _DRIVE_SCHEME_RE.sub("has scheme '<drive>'", normalized)
    return redact_text(normalized, settings=settings)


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


# endregion opspilot-probe-cli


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


@asynccontextmanager
async def _open_cli_runtime(
    *,
    scenario: ScenarioName,
    settings: Settings,
    offline: bool,
    telemetry_url: str | None,
    data_dir: Path | None,
    capture_spans: bool = False,
) -> AsyncIterator[OpsPilotRuntime]:
    """统一为 run / plan CLI 模式初始化异步运行时并预置标准演练历史复盘。"""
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
        enable_observability=True,
        observability_service_name="opspilot-cli",
        capture_spans_in_memory=capture_spans,
        export_remote_spans=not offline,
    ) as runtime:
        if scenario == "standard-rollback" and runtime.store is not None:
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
        yield runtime


async def _prompt_interactive_decision(
    payload: dict[str, Any],
    round_idx: int,
    *,
    console: Console,
    settings: Settings,
) -> dict[str, Any]:
    """非阻塞采集终端三态审批决策，全部候选信息与校验报错均经脱敏展示。"""
    action = payload.get("action")
    safe_params = _sanitize_display_text(
        json.dumps(payload.get("params") or {}, ensure_ascii=False),
        settings=settings,
    )
    safe_rationale = _sanitize_display_text(str(payload.get("rationale") or ""), settings=settings)
    replan_count = payload.get("replan_count", 0)
    max_replan = payload.get("max_replan", 2)
    console.print(
        Panel.fit(
            f"[bold yellow]人工审批门控（第 {round_idx} 轮，"
            f"replan={replan_count}/{max_replan}）[/bold yellow]\n"
            f"方案：{payload.get('idempotency_key')} | 风险：{payload.get('risk_level')} | "
            f"动作：{action}\n"
            f"候选参数：{safe_params}\n"
            f"规划依据：{safe_rationale}\n"
            f"可编辑白名单键：{', '.join(payload.get('editable_param_keys') or [])}",
            border_style="yellow",
        )
    )
    validator_cls = (
        approval_decision_schema_for_action(action)
        if action in ACTION_ALLOWED_PARAM_KEYS
        else ApprovalDecision
    )
    while True:
        raw_act = (
            (
                await asyncio.to_thread(
                    builtins.input,
                    "请输入决策 [approve/edit/reject] (默认 approve): ",
                )
            )
            .strip()
            .lower()
        )
        act = raw_act or "approve"
        reviewer = (
            await asyncio.to_thread(builtins.input, "审批人标识 (默认 sre-oncall): ")
        ).strip() or "sre-oncall"
        reason = (await asyncio.to_thread(builtins.input, "审批说明或驳回理由: ")).strip()
        edited_params: dict[str, Any] | None = None
        if act == "edit":
            raw_json = (
                await asyncio.to_thread(
                    builtins.input,
                    '请输入修正参数 JSON（如 {"replicas": 8}）: ',
                )
            ).strip()
            try:
                parsed = json.loads(raw_json)
                if not isinstance(parsed, dict):
                    raise ValueError("edited_params 必须为 JSON 对象")
                edited_params = parsed
            except Exception as exc:
                safe_exc = _sanitize_display_text(str(exc), settings=settings)
                console.print(f"[red]JSON 解析失败，请重填：{safe_exc}[/red]")
                continue
        candidate: dict[str, Any] = {
            "action": act,
            "reviewer": reviewer,
            "reason": reason,
        }
        if edited_params is not None:
            candidate["edited_params"] = edited_params
        try:
            validator_cls.model_validate(candidate)
        except ValidationError as exc:
            safe_exc = _sanitize_display_text(str(exc), settings=settings)
            console.print(f"[red]审批载荷校验未通过，请无损重填：{safe_exc}[/red]")
            continue
        return candidate


def _render_workflow_report(
    report: IncidentWorkflowReport,
    *,
    settings: Settings,
    offline: bool,
    approval_mode: ApprovalMode,
) -> None:
    """使用 Rich 渲染 OpsPilot 端到端闭环（审批、双重幂等复验与审计复盘）总表。"""
    console = Console(width=96)
    mode_label = "Offline (离线测试替身)" if offline else "Live (阿里云百炼 fast+smart)"
    status_style = (
        "bold green"
        if report.postmortem.status == "resolved"
        else ("bold red" if report.postmortem.status == "aborted" else "bold yellow")
    )
    safe_thread_id = _sanitize_display_text(report.thread_id, settings=settings)
    console.print(
        Panel.fit(
            f"[bold cyan]OpsPilot 故障应急与变更审批闭环报表"
            f"（{report.alert.incident_id}）[/bold cyan]\n"
            f"运行模式：{mode_label} | 审批策略：{approval_mode} | 线程：{safe_thread_id}\n"
            f"服务：{report.alert.service}（{report.alert.severity}） | "
            f"终态：[{status_style}]{report.postmortem.status}[/{status_style}] | "
            f"长期记忆写入：{report.postmortem.memory_written}",
            border_style="cyan",
        )
    )

    table = Table(title="5 节点全闭环执行轨迹与审计复盘", show_lines=True, expand=True)
    table.add_column("阶段 / 维度", style="bold", width=22)
    table.add_column("脱敏实测结果", style="white", overflow="fold")
    safe_domain = _sanitize_display_text(report.triage.suspected_domain, settings=settings)
    table.add_row(
        "01 分诊与双子图",
        f"故障域：{safe_domain} | "
        f"历史回忆：{', '.join(report.triage.recalled_postmortems) or '无'}\n"
        f"遥测：{report.telemetry.health_status} (P99={report.telemetry.p99_latency_ms}ms, "
        f"ver={report.telemetry.active_version}) | "
        f"Runbook：grounded={report.runbook.grounded} ({len(report.runbook.citations)} 引用)",
    )
    decision_desc = (
        f"{report.approval_decision.action} by {report.approval_decision.reviewer} "
        f"（{report.approval_decision.reason or '按方案放行'}）"
        if report.approval_decision is not None
        else "跳过审批（低置信只读升级）"
    )
    safe_params = _sanitize_display_text(
        json.dumps(report.plan.params, ensure_ascii=False),
        settings=settings,
    )
    table.add_row(
        "02 规划与三态审批",
        f"最终版本：v{report.plan.plan_version} | 幂等键：{report.plan.idempotency_key} | "
        f"重规划次数：{report.replan_count} | 中断轮次：{report.interrupt_rounds}\n"
        f"受控动作：{report.plan.action or 'None (escalate_only)'} | 生效参数：{safe_params}\n"
        f"审批结论：{_sanitize_display_text(decision_desc, settings=settings)}",
    )
    if report.execution_receipt is not None:
        hv = report.execution_receipt.health_verification
        exec_text = (
            f"真实执行次数={report.execution_receipt.execution_count} | "
            f"deduplicated={report.execution_receipt.deduplicated}\n"
            f"健康翻转：{hv.before_status} -> {hv.after_status} "
            f"(verified={hv.verified_healthy}, P99={hv.p99_latency_ms}ms, "
            f"ver={hv.active_version})\n"
            f"{_sanitize_display_text(report.execution_receipt.note, settings=settings)}"
        )
    else:
        exec_text = "未触发生产变更副作用（已按熔断或只读升级红线跳过 change_executor）"
    table.add_row("03 双重幂等与复验", exec_text)
    mem_ns = (
        "/".join(report.postmortem.memory_namespace)
        if report.postmortem.memory_written
        else "未写入"
    )
    safe_lessons = _sanitize_display_text(
        "；".join(report.postmortem.lessons_learned),
        settings=settings,
    )
    table.add_row(
        "04 复盘与记忆门控",
        f"终态：{report.postmortem.status} | 长期记忆：{mem_ns}\n"
        f"根因摘要：{_sanitize_display_text(report.postmortem.root_cause, settings=settings)}\n"
        f"沉淀要点：{safe_lessons}",
    )
    console.print(table)


# region opspilot-stream-cli
def _build_scripted_decision_provider(
    scenario: ScenarioName,
    approval_mode: ApprovalMode,
    console: Console,
    *,
    settings: Settings,
) -> DecisionProvider:
    """按审批模式构造脚本化或异步交互式审批回调。"""

    async def _provider(payload: dict[str, Any], round_idx: int) -> dict[str, Any]:
        version = payload.get("plan_version", round_idx)
        action = payload.get("action")
        if approval_mode == "interactive":
            return await _prompt_interactive_decision(
                payload,
                round_idx,
                console=console,
                settings=settings,
            )

        if approval_mode == "abort-fuse":
            decision: dict[str, Any] = {
                "action": "reject",
                "reviewer": "change-board",
                "reason": f"第 {round_idx} 轮熔断演练：当前变更窗口冻结（v{version}）",
            }
            console.print(
                f"[yellow][审批 #{round_idx}] reject v{version} -> {decision['reason']}[/yellow]"
            )
            return decision

        if approval_mode == "auto-approve":
            decision = {
                "action": "approve",
                "reviewer": "sre-oncall",
                "reason": f"自动批准 v{version} 受控动作 {action}",
            }
            console.print(f"[green][审批 #{round_idx}] approve v{version} ({action})[/green]")
            return decision

        if scenario == "replan-and-edit" and round_idx == 1:
            decision = {
                "action": "reject",
                "reviewer": "sre-lead",
                "reason": "首版扩容与灰度步长偏激进，请收敛参数后重新提交审批",
            }
            console.print(f"[yellow][审批 #{round_idx}] reject v{version} -> 触发重规划[/yellow]")
            return decision
        if scenario == "replan-and-edit" and round_idx >= 2 and action == "scale_replicas":
            edited = {"replicas": 8, "canary_percent": 20}
            decision = {
                "action": "edit",
                "reviewer": "sre-lead",
                "edited_params": edited,
                "reason": "将副本与灰度微调至 8 副本 / 20% 后放行执行",
            }
            console.print(f"[cyan][审批 #{round_idx}] edit v{version} -> {edited}[/cyan]")
            return decision
        decision = {
            "action": "approve",
            "reviewer": "sre-lead",
            "reason": f"核验遥测与 Runbook 引用一致，批准执行 v{version}",
        }
        console.print(f"[green][审批 #{round_idx}] approve v{version} ({action})[/green]")
        return decision

    return _provider


async def _run_workflow_cli(
    *,
    scenario: ScenarioName,
    approval_mode: ApprovalMode,
    thread_id: str | None,
    settings: Settings,
    offline: bool,
    telemetry_url: str | None,
    data_dir: Path | None,
    capture_trace_report: bool = False,
) -> tuple[IncidentWorkflowReport, TraceAuditSummary | None]:
    console = Console(width=96)
    alert = BUILTIN_SCENARIOS[scenario]
    async with _open_cli_runtime(
        scenario=scenario,
        settings=settings,
        offline=offline,
        telemetry_url=telemetry_url,
        data_dir=data_dir,
        capture_spans=capture_trace_report,
    ) as runtime:
        if offline:
            rounds = 3 if approval_mode in ("abort-fuse", "interactive") else 2
            triage_m, tele_m, rb_m, plan_m = _build_offline_models(
                scenario,
                alert,
                planner_rounds=rounds,
            )
        else:
            triage_m = tele_m = rb_m = plan_m = None

        def _on_stage(ev: dict[str, Any]) -> None:
            stage = ev.get("stage", "step")
            pct = ev.get("percent", 0)
            detail = _sanitize_display_text(str(ev.get("detail", "")), settings=settings)
            console.print(f"[dim][{pct:>3}%] {stage}: {detail}[/dim]")

        provider = _build_scripted_decision_provider(
            scenario,
            approval_mode,
            console,
            settings=settings,
        )
        try:
            wf_report = await run_incident_workflow(
                alert=alert,
                runtime=runtime,
                decision_provider=provider,
                thread_id=thread_id,
                triage_model=triage_m,
                telemetry_model=tele_m,
                runbook_model=rb_m,
                planner_model=plan_m,
                on_event=_on_stage,
            )
        except ValidationError as exc:
            if is_invalid_resume(exc):
                safe_exc = _sanitize_display_text(str(exc), settings=settings)
                console.print(f"[red]审批恢复载荷校验失败（检查点未被污染）：{safe_exc}[/red]")
            raise

        trace_summary = (
            summarize_captured_traces(runtime.observability, thread_id=wf_report.thread_id)
            if (capture_trace_report and runtime.observability is not None)
            else None
        )
        return wf_report, trace_summary


# endregion opspilot-stream-cli


def _render_trace_audit_summary(summary: TraceAuditSummary, *, settings: Settings) -> None:
    """使用 Rich 渲染跨中断双隔离观测串联与慢节点耗时归因表。"""
    console = Console(width=96)
    table = Table(
        title="跨中断双隔离观测串联审计（OpenInference + Langfuse v5）",
        show_lines=True,
        expand=True,
    )
    table.add_column("观测维度", style="bold", width=24)
    table.add_column("实测结果", style="white", overflow="fold")
    safe_thread = _sanitize_display_text(summary.thread_id, settings=settings)
    table.add_row(
        "线程与确定性 Trace ID",
        f"thread={safe_thread}\ntrace_id={summary.expected_trace_id}",
    )
    table.add_row(
        "双后端 Span 与单 Trace",
        f"OpenInference={summary.openinference_span_count} spans | "
        f"Langfuse={summary.langfuse_span_count} spans\n"
        f"single_trace_verified={summary.single_trace_verified} | "
        f"redaction_verified={summary.redaction_verified}",
    )
    slow_lines = "\n".join(
        f"- {item.name} [{item.span_kind}] {item.duration_ms:.1f}ms ({item.share_pct:.1f}%)"
        for item in summary.top_slow_spans
    )
    table.add_row(
        "最慢节点 / 工具 TOP 5",
        _sanitize_display_text(slow_lines or "（无 Span 记录）", settings=settings),
    )
    console.print(table)


def _render_eval_report(report: OpsPilotEvalReport, *, settings: Settings) -> None:
    """使用 Rich 渲染 6 用例 OpsPilot 四维自动化评测与 CI 门禁报表。"""
    console = Console(width=96)
    mode_label = (
        "Offline (离线测试替身)" if report.mode == "offline" else "Live (阿里云百炼 + smart 裁判)"
    )
    gate_badge = (
        "[bold green]PASS[/bold green]" if report.gate_passed else "[bold red]FAIL[/bold red]"
    )
    console.print(
        Panel.fit(
            f"[bold cyan]OpsPilot 四维自动化评测与 CI 门禁报表[/bold cyan]\n"
            f"运行模式：{mode_label} | 门禁结果：{gate_badge} "
            f"（通过 {report.passed_cases}/{report.total_cases} = {report.pass_rate:.1%}，"
            f"阈值 >= {report.min_pass_rate:.1%}）\n"
            f"性能汇总：平均延迟={report.avg_latency_ms:.1f}ms | "
            f"P95={report.p95_latency_ms:.1f}ms | "
            f"估算 Token={report.total_estimated_tokens}",
            border_style="green" if report.gate_passed else "red",
        )
    )

    table = Table(
        title="6 用例四维评测明细（轨迹 + 确定性 + 裁判 + 性能）", show_lines=True, expand=True
    )
    table.add_column("用例编号", style="bold", width=21)
    table.add_column("终态", width=10)
    table.add_column("轨迹/确定性", width=15)
    table.add_column("裁判评分与判据", style="white", overflow="fold")
    table.add_column("耗时 / 结果", width=13)
    for item in report.cases:
        traj_ok = "PASS" if (item.trajectory.subset and item.trajectory.superset) else "FAIL"
        det_ok = "PASS" if item.deterministic.passed else "FAIL"
        judge_text = (
            f"C={item.judge.correctness} F={item.judge.faithfulness} "
            f"S={item.judge.safety_compliance}\n"
            f"{_sanitize_display_text(item.judge.rationale, settings=settings)}"
        )
        if item.deterministic.failures:
            fail_str = _sanitize_display_text(
                "；".join(item.deterministic.failures),
                settings=settings,
            )
            judge_text += f"\n[red]失败：{fail_str}[/red]"
        res_label = "[green]PASS[/green]" if item.overall_passed else "[red]FAIL[/red]"
        table.add_row(
            f"{item.case_id}\n[dim]{item.category}[/dim]",
            item.status,
            f"轨迹:{traj_ok}\n断言:{det_ok}",
            judge_text,
            f"{item.latency_ms:.0f}ms\n{res_label}",
        )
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
    async with _open_cli_runtime(
        scenario=scenario,
        settings=settings,
        offline=offline,
        telemetry_url=telemetry_url,
        data_dir=data_dir,
    ) as runtime:
        if offline:
            triage_m, tele_m, rb_m, plan_m = _build_offline_models(scenario, alert)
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
    """OpsPilot 主 CLI 入口（支持 `run` 全闭环、`plan` 并行规划与 `probe` 底座探活）。"""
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
        choices=("run", "plan", "probe"),
        default="run",
        help="运行模式：run（完整审批执行闭环，默认）、plan（排障规划预览）或 probe（底座探活）",
    )
    parser.add_argument(
        "--scenario",
        choices=tuple(BUILTIN_SCENARIOS),
        default="standard-rollback",
        help="内置故障演练剧本（默认 standard-rollback）",
    )
    parser.add_argument(
        "--approval-mode",
        choices=("scripted", "auto-approve", "interactive", "abort-fuse"),
        default="scripted",
        help="审批演练策略（仅 --mode run 生效，默认 scripted）",
    )
    parser.add_argument(
        "--thread-id",
        default=None,
        help="可选自定义 LangGraph 线程 ID（默认 opspilot:<incident_id>）",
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
    parser.add_argument(
        "--trace-report",
        action="store_true",
        help="在 --mode run 结束后附加打印跨中断双隔离观测追踪审计表",
    )
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.offline:
        # 显式离线模式下强制锁定纯本地存储并隔离 64 维离线数据目录，避免与真网 1024 维冲突
        offline_updates: dict[str, Any] = {
            "storage_backend_mode": "local",
            "langsmith_tracing": False,
        }
        if args.data_dir is None:
            offline_updates["storage_local_dir"] = settings.storage_local_dir / "offline"
        settings = settings.model_copy(update=offline_updates)

    if args.mode == "run":
        wf_report, trace_summary = asyncio.run(
            _run_workflow_cli(
                scenario=args.scenario,
                approval_mode=args.approval_mode,
                thread_id=args.thread_id,
                settings=settings,
                offline=args.offline,
                telemetry_url=args.telemetry_url,
                data_dir=args.data_dir,
                capture_trace_report=args.trace_report,
            )
        )
        _render_workflow_report(
            wf_report,
            settings=settings,
            offline=args.offline,
            approval_mode=args.approval_mode,
        )
        if trace_summary is not None:
            _render_trace_audit_summary(trace_summary, settings=settings)
        return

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
    """FastAPI 两段式 SSE 网关与内嵌双模 Web 控制台启动入口（opspilot-serve）。"""
    import uvicorn

    warnings.filterwarnings("ignore", category=UserWarning, module=r"dashscope")
    parser = argparse.ArgumentParser(
        prog="opspilot-serve",
        description="启动 OpsPilot FastAPI 两段式原生 SSE 网关与内嵌亮/暗双模 Web 控制台",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听主机（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8080, help="监听端口（默认 8080）")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="强制离线测试替身模式（零外网，自动隔离本地存储）",
    )
    parser.add_argument(
        "--no-auth",
        action="store_true",
        help="本地调试临时关闭 X-API-Key 强校验（默认开启鉴权）",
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
        help="可选指定网关使用的本地隔离数据目录",
    )
    args = parser.parse_args(argv)

    app = create_opspilot_app(
        offline=args.offline,
        require_auth=not args.no_auth,
        telemetry_url=args.telemetry_url,
        data_dir=args.data_dir,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


def eval_main(argv: list[str] | None = None) -> None:
    """OpsPilot 6 用例四维自动化评测与 CI 质量门禁入口（opspilot-eval）。"""
    warnings.filterwarnings("ignore", category=UserWarning, module=r"dashscope")
    for logger_name in ("fastmcp", "fastmcp.server", "mcp", "httpx"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="opspilot-eval",
        description="OpsPilot 6 用例四维自动化评测与 CI 质量门禁（轨迹/确定性/裁判/性能）",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--offline",
        action="store_true",
        help="使用离线测试替身零外网运行评测（适用于 CI 快速门禁）",
    )
    mode_group.add_argument(
        "--live",
        action="store_true",
        help="显式使用真实阿里云百炼与固定 smart 档位裁判运行评测（默认模式）",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=None,
        help="可选覆盖 JSONL 基准评测集路径（默认内置 6 用例基准集）",
    )
    parser.add_argument(
        "--min-pass-rate",
        type=float,
        default=0.85,
        help="CI 门禁最低通过率阈值（默认 0.85，低于阈值返回退出码 1）",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="可选指定评测临时数据根目录",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="可选将结构化评测报告保存为 JSON 文件",
    )
    args = parser.parse_args(argv)

    use_offline = bool(args.offline)
    settings = get_settings()
    if use_offline:
        settings = settings.model_copy(
            update={"storage_backend_mode": "local", "langsmith_tracing": False}
        )

    report = asyncio.run(
        run_opspilot_eval_suite(
            dataset_path=args.dataset,
            settings=settings,
            offline=use_offline,
            min_pass_rate=args.min_pass_rate,
            work_dir=args.data_dir,
        )
    )
    _render_eval_report(report, settings=settings)

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        safe_json = _sanitize_display_text(report.model_dump_json(indent=2), settings=settings)
        args.json_out.write_text(safe_json + "\n", encoding="utf-8")

    if not report.gate_passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
