"""Lab 06 检查点持久化、Durability、时间旅行与 Functional API 离线/真网测试套件。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from lab_06_checkpoints_time_travel import (
    RiskAssessment,
    build_functional_inspection,
    build_inspection_graph,
    run_crash_resume_demo,
    run_functional_compare_demo,
    run_time_travel_demo,
)
from langchain_learning import Settings, get_settings, open_checkpointer
from langchain_learning.testing import ScriptedToolChatModel

_ISOLATED_ENV_VARS = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "STORAGE_BACKEND_MODE",
    "STORAGE_LOCAL_DIR",
    "POSTGRES_URI",
    "LIVE_TEST_ENABLE_STORAGE",
)


@pytest.fixture(autouse=True)
def isolated_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """隔离宿主机模型与存储环境变量（对 @pytest.mark.live 用例自动豁免）。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _ISOLATED_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def test_crash_resume_compares_sync_durability_vs_exit_hard_crash(tmp_path: Path) -> None:
    """验证 durability='sync' 崩溃续跑不重算上游，而 durability='exit' 硬崩溃后检查点为空。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=RiskAssessment(
                    risk_level="high",
                    recommendation="sync 续跑完成：错误率 4.2% 超阈值，建议排查超时接口。",
                ).model_dump_json()
            ),
            AIMessage(
                content=RiskAssessment(
                    risk_level="high",
                    recommendation="exit 从头重跑完成：错误率 4.2% 超阈值，建议排查超时接口。",
                ).model_dump_json()
            ),
        ]
    )

    report = run_crash_resume_demo(
        model=model,
        settings=settings,
        db_path=tmp_path / "crash_demo.sqlite",
    )

    # durability="sync"：硬崩溃前已同步刷盘 3 条检查点，重启续跑上游拉数计数保持 1 次
    assert report.sync_result.durability == "sync"
    assert report.sync_result.checkpoints_after_crash >= 2
    assert report.sync_result.resumed_from_checkpoint is True
    assert report.sync_result.extract_executions == 1
    assert report.sync_result.final_risk_level == "high"

    # durability="exit"：运行中未刷盘，进程硬崩溃后检查点为空（0 条），必须从头重跑（计数=2）
    assert report.exit_result.durability == "exit"
    assert report.exit_result.checkpoints_after_crash == 0
    assert report.exit_result.resumed_from_checkpoint is False
    assert report.exit_result.extract_executions == 2
    assert report.exit_result.final_risk_level == "high"


def test_single_process_one_shot_fault_hook_resumes_cleanly(tmp_path: Path) -> None:
    """验证通过 build_inspection_graph 注入单进程一次性异常钩子可精准断点续跑。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=RiskAssessment(
                    risk_level="high",
                    recommendation="断点续跑后完成风险研判。",
                ).model_dump_json()
            )
        ]
    )
    extract_calls = {"count": 0}
    fault_armed = {"armed": True}

    def _fail_once(_state: object) -> None:
        if fault_armed["armed"]:
            fault_armed["armed"] = False
            raise TimeoutError("simulated rule engine timeout")

    with open_checkpointer(settings=settings, db_path=tmp_path / "hook.sqlite") as cp:
        graph = build_inspection_graph(
            checkpointer=cp,
            model=model,
            on_validate_hook=_fail_once,
            extract_counter=extract_calls,
        )
        cfg = {"configurable": {"thread_id": "single-proc-hook-1"}}
        initial = {
            "job_id": "INSP-2026-01",
            "error_rate_threshold": 0.02,
            "branch_label": "main",
            "snapshot": {},
            "anomalies": [],
            "rule_status": "pending",
            "risk_level": "pending",
            "recommendation": "",
            "audit_summary": "",
        }
        with pytest.raises(TimeoutError, match="rule engine timeout"):
            graph.invoke(initial, config=cfg, durability="sync")

        assert extract_calls["count"] == 1
        assert graph.get_state(cfg).next == ("validate_rules",)

        resumed = graph.invoke(None, config=cfg, durability="sync")
        assert extract_calls["count"] == 1
        assert resumed["risk_level"] == "high"


def test_time_travel_forks_from_history_and_preserves_original_branch(tmp_path: Path) -> None:
    """验证 get_state_history + update_state(as_node='validate_rules') 分叉重放且原分支完好。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=RiskAssessment(
                    risk_level="high",
                    recommendation="原分支：4.2% 错误率高于 2.0% 阈值，触发告警。",
                ).model_dump_json()
            ),
            AIMessage(
                content=RiskAssessment(
                    risk_level="low",
                    recommendation="分叉分支：大促阈值放宽至 5.0% 后无异常，允许放行。",
                ).model_dump_json()
            ),
        ]
    )

    report = run_time_travel_demo(
        model=model,
        settings=settings,
        db_path=tmp_path / "time_travel.sqlite",
    )

    assert len(report.timeline) >= 5
    assert report.extract_executions == 1
    assert report.original_branch.threshold == 0.02
    assert report.original_branch.rule_status == "alert"
    assert report.original_branch.risk_level == "high"
    assert len(report.original_branch.anomalies) >= 1

    assert report.forked_branch.threshold == 0.05
    assert report.forked_branch.rule_status == "passed"
    assert report.forked_branch.risk_level == "low"
    assert report.forked_branch.anomalies == []
    assert report.forked_branch.checkpoint_id != report.original_branch.checkpoint_id
    assert report.original_branch_preserved is True


def test_functional_api_caches_completed_task_across_crash_resume(tmp_path: Path) -> None:
    """验证 Functional API (@entrypoint + @task) 崩溃续跑复用 @task 缓存，上游不重算。"""
    settings = Settings(_env_file=None, STORAGE_LOCAL_DIR=tmp_path)
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=RiskAssessment(
                    risk_level="high",
                    recommendation="Functional API 续跑完成：复用快照缓存并生成巡检结论。",
                ).model_dump_json()
            )
        ]
    )

    report = run_functional_compare_demo(
        model=model,
        settings=settings,
        db_path=tmp_path / "functional.sqlite",
    )

    assert report.crash_triggered is True
    assert report.extract_executions_before_crash == 1
    assert report.extract_executions_after_resume == 1
    assert report.task_cache_hit is True
    assert report.final_risk_level == "high"

    # 校验公开构图入口可直接编译调用
    with open_checkpointer(settings=settings, db_path=tmp_path / "functional_direct.sqlite") as cp:
        workflow = build_functional_inspection(checkpointer=cp, model=model)
        assert hasattr(workflow, "invoke")


@pytest.mark.live
def test_live_dashscope_time_travel_and_functional_smoke(tmp_path: Path) -> None:
    """阿里云百炼 qwen3.8-flash 端到端真网时间旅行与 Functional API 冒烟测试。"""
    settings = get_settings()
    if not settings.resolve_llm_api_key():
        pytest.skip("未配置 DASHSCOPE_API_KEY / LLM_API_KEY，跳过真网冒烟。")

    tt_report = run_time_travel_demo(
        tier="fast",
        settings=Settings(
            _env_file=".env",
            STORAGE_BACKEND_MODE="local",
            STORAGE_LOCAL_DIR=tmp_path,
        ),
        db_path=tmp_path / "live_tt.sqlite",
    )
    assert tt_report.original_branch.rule_status == "alert"
    assert tt_report.forked_branch.rule_status == "passed"
    assert tt_report.original_branch_preserved is True
    assert tt_report.extract_executions == 1
    assert len(tt_report.forked_branch.recommendation.strip()) >= 8

    fn_report = run_functional_compare_demo(
        tier="fast",
        settings=Settings(
            _env_file=".env",
            STORAGE_BACKEND_MODE="local",
            STORAGE_LOCAL_DIR=tmp_path,
        ),
        db_path=tmp_path / "live_fn.sqlite",
    )
    assert fn_report.task_cache_hit is True
    assert fn_report.extract_executions_after_resume == 1
