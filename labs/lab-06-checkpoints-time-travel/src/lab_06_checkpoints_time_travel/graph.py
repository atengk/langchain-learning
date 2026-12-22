"""Lab 06 核心 StateGraph 巡检工作流、Durability 崩溃恢复对照与时间旅行分叉重放。

全流程严格经由公共底座 `open_checkpointer` 闭环管理 SQLite（WAL）↔ PostgreSQL 检查点，
并通过 `get_chat_model` 获取模型实例，支持离线确定性测试替身与阿里云百炼真网实跑。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from lab_06_checkpoints_time_travel.schemas import (
    BranchSummary,
    CheckpointNodeRecord,
    CrashResumeReport,
    DurabilityMode,
    DurabilityRunResult,
    InspectionState,
    ModelTier,
    RiskAssessment,
    TimeTravelReport,
)
from langchain_learning import (
    Settings,
    get_chat_model,
    get_settings,
    open_checkpointer,
    resolve_storage_backend,
)

DEFAULT_JOB_ID = "INSP-20261222-01"
INITIAL_STRICT_THRESHOLD = 0.02
RELAXED_PROMO_THRESHOLD = 0.05


# region inspection-rules
def fetch_inspection_snapshot(job_id: str) -> dict[str, Any]:
    """模拟长耗时数据仓库聚合巡检快照（确定性零外网样本）。"""
    return {
        "job_id": job_id,
        "window": "2026-12-22 09:00-09:30",
        "total_orders": 124_800,
        "error_rate": 0.042,
        "p99_latency_ms": 620,
        "failed_settlements": 3,
        "context_note": "大促压测流量切换窗口",
    }


def evaluate_snapshot_rules(
    snapshot: dict[str, Any],
    error_rate_threshold: float,
) -> tuple[list[str], str]:
    """根据告警阈值对巡检快照执行确定性规则校验。"""
    anomalies: list[str] = []
    error_rate = float(snapshot.get("error_rate", 0.0))
    if error_rate > error_rate_threshold:
        anomalies.append(
            f"ERR-RATE-SPIKE: 错误率 {error_rate:.1%} 超过告警阈值 {error_rate_threshold:.1%}"
        )
    if int(snapshot.get("p99_latency_ms", 0)) > 1000:
        anomalies.append(f"P99-BREACH: P99 延迟 {snapshot['p99_latency_ms']}ms 超过 1000ms")
    rule_status = "alert" if anomalies else "passed"
    return anomalies, rule_status


def build_risk_prompt(
    *,
    job_id: str,
    branch_label: str,
    threshold: float,
    snapshot: dict[str, Any],
    anomalies: list[str],
    rule_status: str,
) -> list[Any]:
    """构造供 StateGraph 与 Functional API 共同复用的巡检风险研判提示词。"""
    anomaly_text = "\n".join(f"- {item}" for item in anomalies) if anomalies else "无异常告警"
    return [
        SystemMessage(
            content=(
                "你是资深数据平台稳定性巡检专家，请严格按 schema 输出 RiskAssessment JSON。\n"
                "规则：\n"
                "1. 若 rule_status='alert' 且存在错误率超阈值异常，给出 risk_level='high'；\n"
                "2. 若 rule_status='passed' 且无异常，给出 risk_level='low'；\n"
                "3. recommendation 使用一句话简洁中文（不超过 42 字）。"
            )
        ),
        HumanMessage(
            content=(
                f"巡检任务: {job_id}（分支: {branch_label}）\n"
                f"告警阈值: {threshold:.1%}\n"
                f"快照指标: total_orders={snapshot.get('total_orders')}, "
                f"error_rate={float(snapshot.get('error_rate', 0.0)):.1%}, "
                f"p99_latency_ms={snapshot.get('p99_latency_ms')}ms\n"
                f"规则校验状态: {rule_status}\n"
                f"命中异常:\n{anomaly_text}"
            )
        ),
    ]


# endregion inspection-rules


# region build-graph
def build_inspection_graph(
    *,
    checkpointer: BaseCheckpointSaver[Any],
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
    on_validate_hook: Callable[[InspectionState], None] | None = None,
    extract_counter: dict[str, int] | None = None,
) -> Any:
    """构建挂载持久化 Checkpointer 的 4 节点数据巡检 StateGraph。

    Args:
        checkpointer: 由公共 `open_checkpointer` 提供的检查点实例。
        model: 可选外部模型或离线测试替身（为空时延迟至风险研判节点按需从模型工厂获取）。
        tier: 未注入 `model` 时使用的模型工厂档位。
        settings: 可选环境配置快照。
        on_validate_hook: 可选故障注入钩子，在 `validate_rules` 节点执行前触发。
        extract_counter: 可选外部计数器字典（`{"count": 0}`），用于实证断点续跑不重算上游。

    Returns:
        已编译并绑定 `checkpointer` 的 `CompiledStateGraph`。
    """
    counter = extract_counter if extract_counter is not None else {"count": 0}
    structured_cache: dict[str, Any] = {}

    def _get_risk_chain() -> Any:
        if "chain" not in structured_cache:
            resolved = model or get_chat_model(tier=tier, settings=settings)
            structured_cache["chain"] = resolved.with_structured_output(RiskAssessment)
        return structured_cache["chain"]

    def extract_snapshot(state: InspectionState) -> dict[str, Any]:
        """节点 1：模拟长耗时全量指标快照拉取（递增计数以校验续跑是否命中检查点）。"""
        counter["count"] = counter.get("count", 0) + 1
        snap = fetch_inspection_snapshot(state["job_id"])
        return {"snapshot": snap}

    def validate_rules(state: InspectionState) -> dict[str, Any]:
        """节点 2：按可调阈值校验巡检规则，支持一次性故障钩子触发中断。"""
        if on_validate_hook is not None:
            on_validate_hook(state)
        anomalies, rule_status = evaluate_snapshot_rules(
            state["snapshot"],
            state["error_rate_threshold"],
        )
        return {"anomalies": anomalies, "rule_status": rule_status}

    def llm_risk_assess(state: InspectionState) -> dict[str, Any]:
        """节点 3：调用模型工厂输出结构化巡检风险评估与处置建议。"""
        prompt = build_risk_prompt(
            job_id=state["job_id"],
            branch_label=state["branch_label"],
            threshold=state["error_rate_threshold"],
            snapshot=state["snapshot"],
            anomalies=state["anomalies"],
            rule_status=state["rule_status"],
        )
        assessment: RiskAssessment = _get_risk_chain().invoke(prompt)
        return {
            "risk_level": assessment.risk_level,
            "recommendation": assessment.recommendation,
        }

    def publish_audit(state: InspectionState) -> dict[str, Any]:
        """节点 4：收口生成可审计巡检单摘要。"""
        status_cn = "触发告警" if state["rule_status"] == "alert" else "校验通过"
        summary = (
            f"[{state['branch_label']}] {state['job_id']} | "
            f"阈值={state['error_rate_threshold']:.1%} | {status_cn} | "
            f"风险={state['risk_level'].upper()} | {state['recommendation']}"
        )
        return {"audit_summary": summary}

    builder = StateGraph(InspectionState)
    builder.add_node("extract_snapshot", extract_snapshot)
    builder.add_node("validate_rules", validate_rules)
    builder.add_node("llm_risk_assess", llm_risk_assess)
    builder.add_node("publish_audit", publish_audit)

    builder.add_edge(START, "extract_snapshot")
    builder.add_edge("extract_snapshot", "validate_rules")
    builder.add_edge("validate_rules", "llm_risk_assess")
    builder.add_edge("llm_risk_assess", "publish_audit")
    builder.add_edge("publish_audit", END)

    return builder.compile(checkpointer=checkpointer)


# endregion build-graph


def create_initial_inspection_state(
    *,
    job_id: str,
    threshold: float,
    branch_label: str,
) -> InspectionState:
    """构造数据巡检状态机的初始状态字典。"""
    return {
        "job_id": job_id,
        "error_rate_threshold": threshold,
        "branch_label": branch_label,
        "snapshot": {},
        "anomalies": [],
        "rule_status": "pending",
        "risk_level": "pending",
        "recommendation": "",
        "audit_summary": "",
    }


def _to_branch_summary(state: InspectionState, *, checkpoint_id: str) -> BranchSummary:
    """将终态图状态映射为强类型 BranchSummary 供 CLI 与测试对照。"""
    return BranchSummary(
        branch_label=state["branch_label"],
        checkpoint_id=checkpoint_id,
        threshold=state["error_rate_threshold"],
        rule_status=state["rule_status"],
        anomalies=list(state["anomalies"]),
        risk_level=state["risk_level"],
        recommendation=state["recommendation"],
        audit_summary=state["audit_summary"],
    )


# region crash-resume
def _run_single_durability_crash_experiment(
    *,
    durability: DurabilityMode,
    job_id: str,
    thread_id: str,
    cfg: Settings,
    db_path: Path | None,
    model: BaseChatModel | None,
    tier: ModelTier,
) -> DurabilityRunResult:
    """在同一检查点库上先由独立 Worker 模拟 OOM 硬崩溃，再由主进程核验并恢复执行。"""
    effective_backend = resolve_storage_backend(cfg)
    worker_backend_mode = "local" if effective_backend == "sqlite" else "auto"
    worker_env = os.environ.copy()
    if effective_backend == "postgres" and cfg.postgres_uri is not None:
        worker_env["POSTGRES_URI"] = cfg.postgres_uri.get_secret_value().strip()
    else:
        worker_env.pop("POSTGRES_URI", None)

    with tempfile.NamedTemporaryFile(
        prefix=f"lab06_{durability}_",
        suffix=".txt",
        delete=False,
    ) as tmp_file:
        counter_file = Path(tmp_file.name)

    try:
        worker_cmd = [
            sys.executable,
            "-m",
            "lab_06_checkpoints_time_travel._crash_worker",
            "--thread-id",
            thread_id,
            "--durability",
            durability,
            "--job-id",
            job_id,
            "--threshold",
            str(INITIAL_STRICT_THRESHOLD),
            "--local-dir",
            str(cfg.storage_local_dir),
            "--backend-mode",
            worker_backend_mode,
            "--counter-file",
            str(counter_file),
        ]
        if db_path is not None:
            worker_cmd.extend(["--db-path", str(db_path)])

        proc = subprocess.run(worker_cmd, env=worker_env, check=False)
        if proc.returncode != 137:
            raise RuntimeError(
                f"崩溃模拟 Worker 未按预期返回 OOM 退出码 137（实际返回 {proc.returncode}）。"
            )
        worker_extracts = int(counter_file.read_text(encoding="utf-8").strip() or "0")
    finally:
        counter_file.unlink(missing_ok=True)

    resume_counter = {"count": 0}
    with open_checkpointer(settings=cfg, db_path=db_path) as cp:
        graph = build_inspection_graph(
            checkpointer=cp,
            model=model,
            tier=tier,
            settings=cfg,
            extract_counter=resume_counter,
        )
        run_cfg = {"configurable": {"thread_id": thread_id}}
        history_after_crash = list(graph.get_state_history(run_cfg))
        state_after_crash = graph.get_state(run_cfg)
        next_nodes = list(state_after_crash.next)

        if history_after_crash and next_nodes:
            # 存在已落盘检查点：直接传 None 断点续跑，绝不重复执行上游 extract_snapshot
            final_state: InspectionState = graph.invoke(
                None,
                config=run_cfg,
                durability=durability,
            )
            resumed = True
        else:
            # 检查点为空：只能传入完整初始状态从头重跑（上游耗时拉数被迫再算一次）
            initial_state = create_initial_inspection_state(
                job_id=job_id,
                threshold=INITIAL_STRICT_THRESHOLD,
                branch_label=f"restart-{durability}",
            )
            final_state = graph.invoke(
                initial_state,
                config=run_cfg,
                durability=durability,
            )
            resumed = False

    return DurabilityRunResult(
        durability=durability,
        thread_id=thread_id,
        worker_exit_code=proc.returncode,
        checkpoints_after_crash=len(history_after_crash),
        next_nodes_after_crash=next_nodes,
        resumed_from_checkpoint=resumed,
        extract_executions=worker_extracts + resume_counter["count"],
        final_risk_level=final_state["risk_level"],
        final_recommendation=final_state["recommendation"],
    )


def run_crash_resume_demo(
    *,
    job_id: str = DEFAULT_JOB_ID,
    tier: ModelTier = "fast",
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
) -> CrashResumeReport:
    """运行场景 1：实证 durability='sync' 断点续跑 vs durability='exit' 硬崩溃丢检查点。"""
    cfg = settings or get_settings()
    resolved_db = Path(db_path) if db_path is not None else None
    run_suffix = uuid.uuid4().hex[:8]

    sync_res = _run_single_durability_crash_experiment(
        durability="sync",
        job_id=job_id,
        thread_id=f"lc-learn-lab06-sync-{run_suffix}",
        cfg=cfg,
        db_path=resolved_db,
        model=model,
        tier=tier,
    )
    exit_res = _run_single_durability_crash_experiment(
        durability="exit",
        job_id=job_id,
        thread_id=f"lc-learn-lab06-exit-{run_suffix}",
        cfg=cfg,
        db_path=resolved_db,
        model=model,
        tier=tier,
    )
    return CrashResumeReport(
        job_id=job_id,
        storage_backend=resolve_storage_backend(cfg),
        sync_result=sync_res,
        exit_result=exit_res,
    )


# endregion crash-resume


# region time-travel
def run_time_travel_demo(
    *,
    job_id: str = DEFAULT_JOB_ID,
    initial_threshold: float = INITIAL_STRICT_THRESHOLD,
    fork_threshold: float = RELAXED_PROMO_THRESHOLD,
    tier: ModelTier = "fast",
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
) -> TimeTravelReport:
    """运行场景 2：列出检查点时间线，回溯并以 update_state(as_node='validate_rules') 分叉重放。"""
    cfg = settings or get_settings()
    thread_id = f"lc-learn-lab06-tt-{uuid.uuid4().hex[:8]}"
    base_cfg = {"configurable": {"thread_id": thread_id}}
    extract_counter = {"count": 0}

    with open_checkpointer(settings=cfg, db_path=db_path) as cp:
        graph = build_inspection_graph(
            checkpointer=cp,
            model=model,
            tier=tier,
            settings=cfg,
            extract_counter=extract_counter,
        )

        # 1. 原主分支：使用偏严阈值（2.0%）完整运行 4 节点，触发高风险告警
        initial_state = create_initial_inspection_state(
            job_id=job_id,
            threshold=initial_threshold,
            branch_label="main-strict-2%",
        )
        orig_final: InspectionState = graph.invoke(
            initial_state,
            config=base_cfg,
            durability="sync",
        )
        orig_final_snap = graph.get_state(base_cfg)
        orig_final_cfg = orig_final_snap.config
        orig_cp_id = str(orig_final_cfg["configurable"]["checkpoint_id"])

        # 2. 遍历 get_state_history()，定位 validate_rules 执行前的历史检查点
        main_history = list(graph.get_state_history(base_cfg))
        before_validate = next(
            snap for snap in main_history if tuple(snap.next) == ("validate_rules",)
        )
        fork_source_cp_id = str(before_validate.config["configurable"]["checkpoint_id"])

        # 3. 结合修正阈值重算规则校验结果，并以 as_node="validate_rules" 注入历史分叉点
        updated_anomalies, updated_status = evaluate_snapshot_rules(
            before_validate.values["snapshot"],
            fork_threshold,
        )
        forked_cfg = graph.update_state(
            before_validate.config,
            {
                "error_rate_threshold": fork_threshold,
                "anomalies": updated_anomalies,
                "rule_status": updated_status,
                "branch_label": f"fork-promo-{fork_threshold:.0%}",
            },
            as_node="validate_rules",
        )
        fork_created_cp_id = str(forked_cfg["configurable"]["checkpoint_id"])

        # 4. 基于新分叉配置调用 invoke(None) 重放下游（零重复执行 extract_snapshot）
        forked_final: InspectionState = graph.invoke(
            None,
            config=forked_cfg,
            durability="sync",
        )
        forked_final_snap = graph.get_state(base_cfg)
        forked_final_cp_id = str(forked_final_snap.config["configurable"]["checkpoint_id"])

        # 5. 回查原主分支终态检查点，实证主分支历史不可变、未被分叉篡改
        verified_orig = graph.get_state(orig_final_cfg)
        original_preserved = (
            verified_orig.values.get("rule_status") == orig_final["rule_status"]
            and verified_orig.values.get("risk_level") == orig_final["risk_level"]
            and verified_orig.values.get("error_rate_threshold") == initial_threshold
            and verified_orig.values.get("audit_summary") == orig_final["audit_summary"]
        )

        # 按时间正序收集全量时间线快照（含原主分支与分叉分支）
        full_history = list(reversed(list(graph.get_state_history(base_cfg))))
        timeline = [
            CheckpointNodeRecord(
                step=int((snap.metadata or {}).get("step", -1)),
                checkpoint_id=str(snap.config["configurable"]["checkpoint_id"]),
                parent_checkpoint_id=(
                    str(snap.parent_config["configurable"]["checkpoint_id"])
                    if snap.parent_config
                    else None
                ),
                next_nodes=list(snap.next),
                branch_label=str(snap.values.get("branch_label", "-")),
                threshold=(
                    float(snap.values["error_rate_threshold"])
                    if "error_rate_threshold" in snap.values
                    else None
                ),
                rule_status=str(snap.values.get("rule_status", "-")),
            )
            for snap in full_history
        ]

    return TimeTravelReport(
        job_id=job_id,
        thread_id=thread_id,
        storage_backend=resolve_storage_backend(cfg),
        extract_executions=extract_counter["count"],
        fork_source_checkpoint_id=fork_source_cp_id,
        fork_created_checkpoint_id=fork_created_cp_id,
        timeline=timeline,
        original_branch=_to_branch_summary(orig_final, checkpoint_id=orig_cp_id),
        forked_branch=_to_branch_summary(forked_final, checkpoint_id=forked_final_cp_id),
        original_branch_preserved=original_preserved,
    )


# endregion time-travel
