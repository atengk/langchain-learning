"""Lab 06 Functional API（@entrypoint + @task）紧凑对照实现。

将同一长耗时数据巡检任务改写为纯 Python 控制流 + `@task` 结果缓存，
用于直观对照 `StateGraph` 与 Functional API 的检查点续跑机制与选型边界。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.func import entrypoint, task

from lab_06_checkpoints_time_travel.graph import (
    DEFAULT_JOB_ID,
    INITIAL_STRICT_THRESHOLD,
    build_risk_prompt,
    evaluate_snapshot_rules,
    fetch_inspection_snapshot,
)
from lab_06_checkpoints_time_travel.schemas import (
    FunctionalCompareReport,
    ModelTier,
    RiskAssessment,
)
from langchain_learning import (
    Settings,
    get_chat_model,
    get_settings,
    open_checkpointer,
    resolve_storage_backend,
)


# region functional-api
def build_functional_inspection(
    *,
    checkpointer: BaseCheckpointSaver[Any],
    model: BaseChatModel | None = None,
    tier: ModelTier = "fast",
    settings: Settings | None = None,
    on_validate_hook: Callable[[dict[str, Any]], None] | None = None,
    extract_counter: dict[str, int] | None = None,
) -> Any:
    """基于 LangGraph Functional API（@entrypoint + @task）构造紧凑巡检工作流。

    每个 `@task` 的返回值会自动落盘至 `checkpointer`；一旦后续步骤中断，
    使用 `workflow.invoke(None, config=cfg)` 恢复时，已完成 `@task` 直接命中缓存而不重跑。
    """
    counter = extract_counter if extract_counter is not None else {"count": 0}
    resolved_model = model or get_chat_model(tier=tier, settings=settings)
    risk_chain = resolved_model.with_structured_output(RiskAssessment)

    @task
    def extract_snapshot_task(job_id: str) -> dict[str, Any]:
        """任务 1：拉取长耗时巡检快照（完成后结果自动写入检查点缓存）。"""
        counter["count"] = counter.get("count", 0) + 1
        return fetch_inspection_snapshot(job_id)

    @task
    def validate_rules_task(snapshot: dict[str, Any], threshold: float) -> dict[str, Any]:
        """任务 2：执行阈值规则校验（支持一次性故障钩子触发中断）。"""
        if on_validate_hook is not None:
            on_validate_hook(snapshot)
        anomalies, rule_status = evaluate_snapshot_rules(snapshot, threshold)
        return {"anomalies": anomalies, "rule_status": rule_status}

    @task
    def assess_risk_task(
        job_id: str,
        threshold: float,
        snapshot: dict[str, Any],
        validation: dict[str, Any],
    ) -> dict[str, str]:
        """任务 3：调用模型工厂生成结构化巡检风险评估。"""
        prompt = build_risk_prompt(
            job_id=job_id,
            branch_label="functional-api",
            threshold=threshold,
            snapshot=snapshot,
            anomalies=validation["anomalies"],
            rule_status=validation["rule_status"],
        )
        assessment: RiskAssessment = risk_chain.invoke(prompt)
        return {
            "risk_level": assessment.risk_level,
            "recommendation": assessment.recommendation,
        }

    @entrypoint(checkpointer=checkpointer)
    def inspection_workflow(payload: dict[str, Any]) -> dict[str, Any]:
        """无需声明 TypedDict/边表，直接以标准 Python 函数编排持久化工作流。"""
        job_id = str(payload["job_id"])
        threshold = float(payload["threshold"])
        snapshot = extract_snapshot_task(job_id).result()
        validation = validate_rules_task(snapshot, threshold).result()
        assessment = assess_risk_task(job_id, threshold, snapshot, validation).result()
        return {
            "job_id": job_id,
            "rule_status": validation["rule_status"],
            "anomalies": validation["anomalies"],
            "risk_level": assessment["risk_level"],
            "recommendation": assessment["recommendation"],
        }

    return inspection_workflow


def run_functional_compare_demo(
    *,
    job_id: str = DEFAULT_JOB_ID,
    threshold: float = INITIAL_STRICT_THRESHOLD,
    tier: ModelTier = "fast",
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
    db_path: str | Path | None = None,
) -> FunctionalCompareReport:
    """运行场景 3：演练 Functional API 中途超时中断后，经 invoke(None) 续跑命中 @task 缓存。"""
    cfg = settings or get_settings()
    thread_id = f"lc-learn-lab06-fn-{uuid.uuid4().hex[:8]}"
    run_cfg = {"configurable": {"thread_id": thread_id}}
    extract_counter = {"count": 0}
    fault_state = {"armed": True}
    crash_msg = ""

    def _transient_validate_timeout(_snapshot: dict[str, Any]) -> None:
        if fault_state["armed"]:
            fault_state["armed"] = False
            raise TimeoutError("规则校验依赖服务瞬态超时（504），触发 Functional API 断点续跑")

    with open_checkpointer(settings=cfg, db_path=db_path) as cp:
        workflow = build_functional_inspection(
            checkpointer=cp,
            model=model,
            tier=tier,
            settings=cfg,
            on_validate_hook=_transient_validate_timeout,
            extract_counter=extract_counter,
        )

        # 1. 首次执行：extract_snapshot_task 完成并入库缓存，validate_rules_task 抛出超时中断
        try:
            workflow.invoke(
                {"job_id": job_id, "threshold": threshold},
                config=run_cfg,
                durability="sync",
            )
        except TimeoutError as exc:
            crash_msg = str(exc)

        extracts_before_crash = extract_counter["count"]

        # 2. 传入 None 从同一 thread_id 恢复：extract_snapshot_task 直接命中缓存不重跑
        final_out: dict[str, Any] = workflow.invoke(
            None,
            config=run_cfg,
            durability="sync",
        )
        extracts_after_resume = extract_counter["count"]

    return FunctionalCompareReport(
        job_id=job_id,
        thread_id=thread_id,
        storage_backend=resolve_storage_backend(cfg),
        crash_triggered=bool(crash_msg),
        crash_message=crash_msg,
        extract_executions_before_crash=extracts_before_crash,
        extract_executions_after_resume=extracts_after_resume,
        task_cache_hit=(
            bool(crash_msg) and extracts_before_crash == 1 and extracts_after_resume == 1
        ),
        final_rule_status=str(final_out["rule_status"]),
        final_risk_level=str(final_out["risk_level"]),
        final_recommendation=str(final_out["recommendation"]),
    )


# endregion functional-api
