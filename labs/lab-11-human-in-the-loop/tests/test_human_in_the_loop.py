"""Lab 11 离线确定性回归测试与阿里云百炼真网冒烟测试。

严格面向最高公开接缝验证外部行为：
1. `ChangeExecutionLedger` 幂等键去重账本；
2. `build_change_approval_graph` 与 `run_change_approval_workflow`（原生 `interrupt`、
   `response_schema` 校验、`is_invalid_resume` 无损重填与节点重入单次执行）；
3. `build_hitl_middleware_agent` 与 `run_middleware_hitl_workflow`（`HumanInTheLoopMiddleware`
   `per_call` 模式、`when=` 条件门控与 `edit`/`reject`/`respond` 恢复）。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langgraph.errors import is_invalid_resume
from langgraph.types import Command
from pydantic import ValidationError

from langchain_learning.storage import open_checkpointer
from langchain_learning.testing import ScriptedToolChatModel


def _isolate_local_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """隔离宿主机环境变量，强制走本地零依赖 SQLite 检查点与离线模式。"""
    for key in (
        "DASHSCOPE_API_KEY",
        "POSTGRES_URI",
        "STORAGE_BACKEND_MODE",
        "STORAGE_LOCAL_DIR",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("STORAGE_BACKEND_MODE", "local")
    monkeypatch.setenv("STORAGE_LOCAL_DIR", str(tmp_path / "local-data"))
    monkeypatch.setenv("LANGGRAPH_STRICT_MSGPACK", "true")


def test_ledger_executes_same_idempotency_key_only_once() -> None:
    """同一 idempotency_key 多次提交时，真实副作用仅执行一次，重放返回 deduplicated=True。"""
    from lab_11_human_in_the_loop import ChangeExecutionLedger, ChangePlan

    ledger = ChangeExecutionLedger()
    plan = ChangePlan(
        change_id="CHG-2026-001",
        idempotency_key="CHG-2026-001:v1",
        plan_version=1,
        service="order-api",
        environment="prod",
        target_replicas=6,
        canary_percent=10,
        risk_level="high",
        summary="大促前订单接口生产环境平滑扩容至 6 副本（10% 灰度）",
    )

    first = ledger.execute_once(plan)
    replay = ledger.execute_once(plan)

    assert first.deduplicated is False
    assert first.execution_count == 1
    assert first.applied_replicas == 6
    assert first.applied_canary_percent == 10

    assert replay.deduplicated is True
    assert replay.execution_count == 1
    assert replay.idempotency_key == first.idempotency_key
    assert ledger.execution_count_for("CHG-2026-001:v1") == 1
    assert ledger.total_executions == 1


def test_native_graph_interrupt_validates_resume_and_executes_once_on_approve(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """原生 StateGraph 暴露 response_schema，非法载荷拦截后可同线程无损批准执行。"""
    from lab_11_human_in_the_loop import (
        ChangeExecutionLedger,
        ChangePlanDraft,
        build_change_approval_graph,
    )

    _isolate_local_env(monkeypatch, tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            ChangePlanDraft(
                target_replicas=10,
                canary_percent=25,
                risk_level="high",
                summary="大促前订单服务生产扩容至 10 副本并先放 25% 灰度验证",
            )
        ],
    )
    ledger = ChangeExecutionLedger()
    config = {"configurable": {"thread_id": "lab11-test-approve"}}

    with open_checkpointer(db_path=tmp_path / "hitl-approve.sqlite") as checkpointer:
        graph = build_change_approval_graph(
            model=model,
            checkpointer=checkpointer,
            ledger=ledger,
        )
        paused = graph.invoke(
            {
                "change_id": "CHG-1101",
                "service": "order-api",
                "environment": "prod",
                "request_summary": "大促前将订单服务扩容应对峰值流量",
            },
            config,
        )

        interrupts = paused.get("__interrupt__", ())
        assert len(interrupts) == 1
        intr = interrupts[0]
        assert intr.response_schema is not None
        assert intr.response_schema.get("title") == "ChangeApprovalDecision"
        assert intr.value["change_id"] == "CHG-1101"
        assert ledger.total_executions == 0

        # 非法恢复载荷（驳回缺 reason）应抛 ValidationError 且 is_invalid_resume=True
        with pytest.raises(ValidationError) as exc_info:
            graph.invoke(
                Command(resume={"action": "reject", "reviewer": "sre-lead", "reason": ""}),
                config,
            )
        assert is_invalid_resume(exc_info.value) is True
        assert ledger.total_executions == 0

        # 同一 thread_id 重新提交合法 approve 载荷无损恢复并进入独立 execute_change 节点
        completed = graph.invoke(
            Command(
                resume={
                    "action": "approve",
                    "reviewer": "sre-lead",
                    "reason": "已确认熔断与回滚脚本就绪，批准执行",
                }
            ),
            config,
        )

        assert completed["status"] == "executed"
        assert completed["receipt"] is not None
        assert completed["receipt"]["applied_replicas"] == 10
        assert completed["receipt"]["applied_canary_percent"] == 25
        assert completed["receipt"]["deduplicated"] is False
        assert ledger.execution_count_for("CHG-1101:v1") == 1
        assert ledger.total_executions == 1


def test_native_graph_edit_and_reject_replan_abort_fuse(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证 edit 参数修正生效、reject 重规划以及触达 max_replan=2 时熔断 aborted 且零副作用。"""
    from lab_11_human_in_the_loop import (
        ChangeExecutionLedger,
        ChangePlanDraft,
        build_change_approval_graph,
    )

    _isolate_local_env(monkeypatch, tmp_path)

    # 1) edit 路径：人工下调副本数与灰度比例后放行执行
    edit_model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            ChangePlanDraft(
                target_replicas=16,
                canary_percent=50,
                risk_level="high",
                summary="订单服务扩容 16 副本 50% 灰度",
            )
        ],
    )
    edit_ledger = ChangeExecutionLedger()
    with open_checkpointer(db_path=tmp_path / "hitl-edit.sqlite") as checkpointer:
        graph = build_change_approval_graph(
            model=edit_model,
            checkpointer=checkpointer,
            ledger=edit_ledger,
        )
        cfg = {"configurable": {"thread_id": "lab11-test-edit"}}
        paused = graph.invoke(
            {
                "change_id": "CHG-1102",
                "service": "order-api",
                "environment": "prod",
                "request_summary": "扩容订单服务",
            },
            cfg,
        )
        assert "__interrupt__" in paused
        done = graph.invoke(
            Command(
                resume={
                    "action": "edit",
                    "edited_replicas": 6,
                    "edited_canary_percent": 10,
                    "reviewer": "sre-oncall",
                    "reason": "收敛首批灰度风险",
                }
            ),
            cfg,
        )
        assert done["status"] == "executed"
        assert done["plan"]["target_replicas"] == 6
        assert done["plan"]["canary_percent"] == 10
        assert done["receipt"]["applied_replicas"] == 6
        assert done["receipt"]["applied_canary_percent"] == 10
        assert edit_ledger.execution_count_for("CHG-1102:v1") == 1

    # 2) reject 连续触达 max_replan=2 熔断为 aborted，全程零执行副作用
    abort_model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            ChangePlanDraft(
                target_replicas=16,
                canary_percent=50,
                risk_level="high",
                summary="首版激进扩容方案",
            ),
            ChangePlanDraft(
                target_replicas=10,
                canary_percent=30,
                risk_level="high",
                summary="二版下调扩容方案",
            ),
            ChangePlanDraft(
                target_replicas=8,
                canary_percent=20,
                risk_level="medium",
                summary="三版保守扩容方案",
            ),
        ],
    )
    abort_ledger = ChangeExecutionLedger()
    with open_checkpointer(db_path=tmp_path / "hitl-abort.sqlite") as checkpointer:
        graph = build_change_approval_graph(
            model=abort_model,
            checkpointer=checkpointer,
            ledger=abort_ledger,
        )
        cfg = {"configurable": {"thread_id": "lab11-test-abort"}}
        step1 = graph.invoke(
            {
                "change_id": "CHG-1103",
                "service": "payment-core",
                "environment": "prod",
                "request_summary": "支付核心扩容",
                "max_replan": 2,
            },
            cfg,
        )
        assert step1["__interrupt__"][0].value["plan_version"] == 1

        step2 = graph.invoke(
            Command(
                resume={"action": "reject", "reviewer": "sec-lead", "reason": "灰度比例仍过高"}
            ),
            cfg,
        )
        assert step2["__interrupt__"][0].value["plan_version"] == 2
        assert step2["__interrupt__"][0].value["replan_count"] == 1

        step3 = graph.invoke(
            Command(
                resume={"action": "reject", "reviewer": "sec-lead", "reason": "缺少备库压测数据"}
            ),
            cfg,
        )
        assert step3["__interrupt__"][0].value["plan_version"] == 3
        assert step3["__interrupt__"][0].value["replan_count"] == 2

        aborted = graph.invoke(
            Command(
                resume={"action": "reject", "reviewer": "sec-lead", "reason": "封网窗口禁止变更"}
            ),
            cfg,
        )
        assert "__interrupt__" not in aborted
        assert aborted["status"] == "aborted"
        assert aborted["replan_count"] == 2
        assert aborted["receipt"] is None
        assert abort_ledger.total_executions == 0


def test_run_change_approval_workflow_end_to_end_with_replay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证主轨端到端工作流：非法重填拦截 + 驳回重拟 + 人工修正执行 + 幂等键重放计数恒为 1。"""
    from lab_11_human_in_the_loop import (
        ChangePlanDraft,
        run_change_approval_workflow,
    )

    _isolate_local_env(monkeypatch, tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [],
        structured_responses=[
            ChangePlanDraft(
                target_replicas=14,
                canary_percent=50,
                risk_level="high",
                summary="首版订单接口生产扩容 14 副本并放量 50% 灰度",
            ),
            ChangePlanDraft(
                target_replicas=8,
                canary_percent=20,
                risk_level="medium",
                summary="重拟收敛方案：8 副本并先放 20% 灰度观察 15 分钟",
            ),
        ],
    )

    report = run_change_approval_workflow(
        model=model,
        db_path=tmp_path / "workflow-native.sqlite",
    )

    assert report.storage_backend == "sqlite"
    assert report.status == "executed"
    assert report.plan_version == 2
    assert report.replan_count == 1
    assert report.response_schema_title == "ChangeApprovalDecision"
    assert report.invalid_resume_caught is True
    assert report.final_plan.target_replicas == 6
    assert report.final_plan.canary_percent == 10
    assert report.receipt is not None and report.receipt.deduplicated is False
    assert report.replay_receipt is not None and report.replay_receipt.deduplicated is True
    assert report.ledger_execution_count == 1


def test_hitl_middleware_when_predicate_auto_approves_readonly_and_staging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """HumanInTheLoopMiddleware(per_call, when=...) 对只读查询与预发变更零中断自动放行。"""
    from lab_11_human_in_the_loop import build_hitl_middleware_agent

    _isolate_local_env(monkeypatch, tmp_path)
    applied: list[str] = []
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-health-1",
                        "name": "inspect_service_health",
                        "args": {"service": "order-api"},
                    },
                    {
                        "id": "call-staging-1",
                        "name": "apply_release_change",
                        "args": {"service": "order-api", "environment": "staging", "replicas": 4},
                    },
                ],
            ),
            AIMessage(content="order-api 健康正常，预发环境已自动扩容至 4 副本。"),
        ]
    )
    cfg = {"configurable": {"thread_id": "lab11-mw-auto"}}

    with open_checkpointer(db_path=tmp_path / "mw-auto.sqlite") as checkpointer:
        agent = build_hitl_middleware_agent(
            model=model,
            checkpointer=checkpointer,
            applied_log=applied,
        )
        result = agent.invoke(
            {"messages": [{"role": "user", "content": "检查 order-api 健康并将预发扩容到 4 副本"}]},
            cfg,
        )

        assert "__interrupt__" not in result
        assert applied == ["order-api:staging:4"]
        assert "预发环境已自动扩容" in str(result["messages"][-1].content)


def test_hitl_middleware_per_call_supports_edit_reject_and_respond(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """生产环境写操作触发 per_call ToolApprovalRequest，完整支持 edit / reject / respond 恢复。"""
    from lab_11_human_in_the_loop import build_hitl_middleware_agent

    _isolate_local_env(monkeypatch, tmp_path)
    applied: list[str] = []
    model = ScriptedToolChatModel.from_messages(
        [
            # Turn 1: prod edit -> 12 改为 4
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-prod-edit",
                        "name": "apply_release_change",
                        "args": {"service": "order-api", "environment": "prod", "replicas": 12},
                    }
                ],
            ),
            AIMessage(content="已按审批人修正后的 4 副本完成生产发布。"),
            # Turn 2: prod reject -> 零执行
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-prod-reject",
                        "name": "apply_release_change",
                        "args": {"service": "payment-core", "environment": "prod", "replicas": 20},
                    }
                ],
            ),
            AIMessage(content="收到驳回，未执行 payment-core 生产扩容。"),
            # Turn 3: prod respond -> 人工代答，工具跳过执行但收到成功 ToolMessage
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-prod-respond",
                        "name": "apply_release_change",
                        "args": {"service": "inventory-api", "environment": "prod", "replicas": 8},
                    }
                ],
            ),
            AIMessage(content="已记录值班长手动通过工单完成的扩容结果。"),
        ]
    )

    with open_checkpointer(db_path=tmp_path / "mw-decisions.sqlite") as checkpointer:
        agent = build_hitl_middleware_agent(
            model=model,
            checkpointer=checkpointer,
            applied_log=applied,
        )

        # 1) edit
        cfg1 = {"configurable": {"thread_id": "lab11-mw-edit"}}
        p1 = agent.invoke(
            {"messages": [{"role": "user", "content": "将 order-api 生产扩容到 12 副本"}]},
            cfg1,
        )
        intr1 = p1["__interrupt__"][0]
        assert intr1.value["type"] == "tool_approval"
        assert intr1.value["name"] == "apply_release_change"
        assert intr1.response_schema is not None
        r1 = agent.invoke(
            Command(
                resume={
                    intr1.id: {
                        "type": "edit",
                        "edited_action": {
                            "name": "apply_release_change",
                            "args": {
                                "service": "order-api",
                                "environment": "prod",
                                "replicas": 4,
                            },
                        },
                    }
                }
            ),
            cfg1,
        )
        assert "__interrupt__" not in r1
        assert applied == ["order-api:prod:4"]

        # 2) reject
        cfg2 = {"configurable": {"thread_id": "lab11-mw-reject"}}
        p2 = agent.invoke(
            {"messages": [{"role": "user", "content": "将 payment-core 生产扩容到 20 副本"}]},
            cfg2,
        )
        intr2 = p2["__interrupt__"][0]
        r2 = agent.invoke(
            Command(
                resume={
                    intr2.id: {
                        "type": "reject",
                        "message": "支付核心大促封网期禁止扩容",
                    }
                }
            ),
            cfg2,
        )
        assert "__interrupt__" not in r2
        assert applied == ["order-api:prod:4"]

        # 3) respond（人工代答跳过工具副作用，返回合成成功 ToolMessage）
        cfg3 = {"configurable": {"thread_id": "lab11-mw-respond"}}
        p3 = agent.invoke(
            {"messages": [{"role": "user", "content": "将 inventory-api 生产扩容到 8 副本"}]},
            cfg3,
        )
        intr3 = p3["__interrupt__"][0]
        r3 = agent.invoke(
            Command(
                resume={
                    intr3.id: {
                        "type": "respond",
                        "message": "已由值班长通过离线应急通道完成 8 副本扩容（回执 MANUAL-88）。",
                    }
                }
            ),
            cfg3,
        )
        assert "__interrupt__" not in r3
        assert applied == ["order-api:prod:4"]
        tool_msgs = [m for m in r3["messages"] if getattr(m, "type", "") == "tool"]
        assert any("MANUAL-88" in str(m.content) for m in tool_msgs)


def test_run_middleware_hitl_workflow_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证对照轨工作流一站式覆盖：只读/预发自动放行、生产 edit 修正与生产 reject 拦截。"""
    from lab_11_human_in_the_loop import run_middleware_hitl_workflow

    _isolate_local_env(monkeypatch, tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "mw-1",
                        "name": "inspect_service_health",
                        "args": {"service": "order-api"},
                    },
                    {
                        "id": "mw-2",
                        "name": "apply_release_change",
                        "args": {"service": "order-api", "environment": "staging", "replicas": 4},
                    },
                ],
            ),
            AIMessage(content="order-api 健康正常，预发已扩容至 4 副本。"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "mw-3",
                        "name": "apply_release_change",
                        "args": {"service": "order-api", "environment": "prod", "replicas": 12},
                    }
                ],
            ),
            AIMessage(content="order-api 生产已按修正后的 4 副本生效。"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "mw-4",
                        "name": "apply_release_change",
                        "args": {"service": "payment-core", "environment": "prod", "replicas": 20},
                    }
                ],
            ),
            AIMessage(content="payment-core 生产扩容已被驳回，未发生线上变更。"),
        ]
    )

    report = run_middleware_hitl_workflow(
        model=model,
        db_path=tmp_path / "workflow-mw.sqlite",
    )

    assert report.storage_backend == "sqlite"
    assert len(report.records) == 3
    assert report.records[0].interrupted is False
    assert report.records[0].decision_type == "auto_approved"
    assert report.records[1].interrupted is True
    assert report.records[1].has_response_schema is True
    assert report.records[1].decision_type == "edit"
    assert report.records[2].interrupted is True
    assert report.records[2].decision_type == "reject"
    assert report.applied_changes == ["order-api:staging:4", "order-api:prod:4"]


@pytest.mark.live
def test_live_dual_track_hitl_workflows(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """阿里云百炼真网双轨冒烟测试：按 ADR-0001/0002 中立解析密钥并强制本地 SQLite 检查点。"""
    from lab_11_human_in_the_loop import (
        run_change_approval_workflow,
        run_middleware_hitl_workflow,
    )
    from langchain_learning.config import get_settings

    # 遵循 ADR-0002：本真网冒烟聚焦对话模型，强制走本地 SQLite，避免意外连入宿主机外部 PostgreSQL
    monkeypatch.setenv("STORAGE_BACKEND_MODE", "local")
    settings = get_settings()
    if settings.resolve_llm_api_key() is None:
        pytest.skip("未配置对话模型鉴权密钥（LLM_API_KEY / DASHSCOPE_API_KEY），跳过真网冒烟测试。")

    native_report = run_change_approval_workflow(
        tier="fast",
        settings=settings,
        db_path=tmp_path / "live-native.sqlite",
    )
    assert native_report.status == "executed"
    assert native_report.invalid_resume_caught is True
    assert native_report.plan_version == 2
    assert native_report.ledger_execution_count == 1
    assert native_report.replay_receipt is not None and native_report.replay_receipt.deduplicated

    mw_report = run_middleware_hitl_workflow(
        tier="fast",
        settings=settings,
        db_path=tmp_path / "live-mw.sqlite",
    )
    assert len(mw_report.records) == 3
    assert mw_report.records[0].interrupted is False
    assert mw_report.records[1].interrupted is True
    assert mw_report.records[2].interrupted is True
    assert "order-api:prod:4" in mw_report.applied_changes
    assert not any(item.startswith("payment-core:prod:") for item in mw_report.applied_changes)
