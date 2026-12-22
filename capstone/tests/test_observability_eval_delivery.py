"""OpsPilot 跨中断观测串联、四维评测 CI 门禁与双模存储切换回归测试。

围绕工单 #42 全部公开接缝执行 100% 离线确定性验证 + 真网按需冒烟：
1. 跨中断观测串联（CLI 工作流 + FastAPI 两段式 SSE 网关）：挂载 `InMemorySpanExporter` 断言
   初始段与恢复段共享同一确定性 Langfuse `trace_id`、OpenInference 与 Langfuse 双后端零交叉污染、
   受控敏感词/认证 URI/非回环 IP 100% 零明文泄露，以及全空观测环境默认静默零外发；
2. 6 用例 JSONL 基准集与 `opspilot-eval` 四维自动化评测引擎：覆盖 `agentevals` 轨迹匹配、
   确定性终态/健康翻转/幂等/防污染记忆/安全红线断言、结构化 Rubric 评测裁判与延迟 Token 统计，
   并验证低于 `--min-pass-rate` 阈值时 `eval_main` 返回非零退出码阻断 CI；
3. 双模存储切换契约：默认本地零依赖回退、显式外部不可达 URI 脱敏 Fail-Fast、
   `STORAGE_BACKEND_MODE=local` 一键无损强制切换本地运行；
4. `@pytest.mark.live`：阿里云百炼真网评测冒烟 + 条件外部存储集成实测。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage
from pydantic import SecretStr

from langchain_learning import (
    DeterministicEmbeddings,
    LocalLexicalReranker,
    ObservabilitySession,
    ScriptedToolChatModel,
    Settings,
    StorageConnectionError,
    get_settings,
    resolve_cache_backend,
    resolve_milvus_backend,
    resolve_storage_backend,
)
from opspilot.cli import eval_main
from opspilot.evaluation import (
    DEFAULT_BENCHMARK_PATH,
    EvalJudgeScorecard,
    load_opspilot_eval_dataset,
    run_opspilot_eval_suite,
)
from opspilot.gateway import DEFAULT_DEMO_TENANT_KEYS, create_opspilot_app
from opspilot.graph import run_incident_workflow
from opspilot.observability import summarize_captured_traces
from opspilot.runtime import open_opspilot_runtime
from opspilot.scenarios import build_offline_scenario_models
from opspilot.schemas import IncidentAlert

DEMO_API_KEY = next(iter(DEFAULT_DEMO_TENANT_KEYS))


@asynccontextmanager
async def _open_test_client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


class TestObservabilityCrossInterrupt:
    """工单 #42 AC1：跨中断双隔离观测串联、确定性 trace_id 与零泄露脱敏回归。"""

    async def test_workflow_cross_interrupt_single_trace_and_zero_secret_leak(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        probe_token = "demo-opspilot-secret-9981"
        probe_ip = "10.91.82.73"
        obs_settings = isolated_local_settings.model_copy(
            update={"redact_extra_secrets": SecretStr(probe_token)}
        )
        alert = IncidentAlert(
            incident_id="INC-OBS-001",
            service="payment-gateway",
            alert_summary=(
                f"payment-gateway 故障：上游 {probe_ip} 凭据 {probe_token} 引发连接池耗尽"
            ),
            severity="P0",
        )
        thread_id = "opspilot:obs-cross-001"
        triage_m, tele_m, rb_m, plan_m = build_offline_scenario_models(
            "standard-rollback",
            alert,
            planner_rounds=2,
        )

        async with open_opspilot_runtime(
            settings=obs_settings,
            embeddings=DeterministicEmbeddings(dimensions=64),
            reranker=LocalLexicalReranker(top_n=2),
            ops_db_path=tmp_path / "ops_state.sqlite",
            milvus_db_path=tmp_path / "ops_milvus.db",
            checkpoint_db_path=tmp_path / "checkpoints.sqlite",
            store_db_path=tmp_path / "store.sqlite",
            reset_ops_db=True,
            enable_observability=True,
            capture_spans_in_memory=True,
            export_remote_spans=False,
        ) as runtime:
            assert runtime.observability is not None
            report = await run_incident_workflow(
                alert=alert,
                runtime=runtime,
                thread_id=thread_id,
                decision_provider=lambda _payload, _idx: {
                    "action": "approve",
                    "reviewer": "sre-audit",
                    "reason": f"审批复核 {probe_ip} 节点与令牌 {probe_token} 后批准回滚",
                },
                triage_model=triage_m,
                telemetry_model=tele_m,
                runbook_model=rb_m,
                planner_model=plan_m,
            )
            assert report.postmortem.status == "resolved"
            summary = summarize_captured_traces(
                runtime.observability,
                thread_id=thread_id,
                secrets_to_verify=(probe_token, probe_ip),
            )
            assert summary.expected_trace_id == ObservabilitySession.create_trace_id(thread_id)
            assert summary.openinference_span_count >= 4
            assert summary.langfuse_span_count >= 2
            assert summary.langfuse_trace_ids == [summary.expected_trace_id]
            assert summary.single_trace_verified is True
            assert summary.redaction_verified is True

    async def test_gateway_two_phase_sse_shares_single_deterministic_trace_id(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        probe_token = "demo-gateway-token-4455"
        obs_settings = isolated_local_settings.model_copy(
            update={"redact_extra_secrets": SecretStr(probe_token)}
        )
        thread_id = "opspilot:gw-trace-001"
        app = create_opspilot_app(
            settings=obs_settings,
            offline=True,
            data_dir=tmp_path / "gw-obs",
            enable_observability=True,
            capture_spans_in_memory=True,
            export_remote_spans=False,
        )
        headers = {"X-API-Key": DEMO_API_KEY}
        async with _open_test_client(app) as client:
            r1 = await client.post(
                "/api/v1/incidents/stream",
                headers=headers,
                json={
                    "incident_id": "INC-GW-OBS-01",
                    "thread_id": thread_id,
                    "service": "payment-gateway",
                    "alert_summary": f"payment-gateway 故障含敏感令牌 {probe_token} 触发连接池耗尽",
                    "severity": "P0",
                },
            )
            assert r1.status_code == 200
            assert "event: interrupt" in r1.text
            assert probe_token not in r1.text

            r2 = await client.post(
                f"/api/v1/incidents/{thread_id}/resume",
                headers=headers,
                json={
                    "action": "approve",
                    "reviewer": "sre-lead",
                    "reason": f"核验 {probe_token} 已脱敏，批准回滚",
                },
            )
            assert r2.status_code == 200
            assert "event: done" in r2.text
            assert probe_token not in r2.text

            obs_session = app.state.gateway_runtime.ops_runtime.observability
            assert obs_session is not None
            summary = summarize_captured_traces(
                obs_session,
                thread_id=thread_id,
                secrets_to_verify=(probe_token,),
            )
            assert summary.single_trace_verified is True
            assert summary.langfuse_trace_ids == [ObservabilitySession.create_trace_id(thread_id)]
            assert summary.openinference_span_count >= 4
            assert summary.langfuse_span_count >= 2
            assert summary.redaction_verified is True

    async def test_observability_is_silent_when_unconfigured(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        async with open_opspilot_runtime(
            settings=isolated_local_settings,
            embeddings=DeterministicEmbeddings(dimensions=64),
            reranker=LocalLexicalReranker(top_n=2),
            ops_db_path=tmp_path / "ops_state.sqlite",
            milvus_db_path=tmp_path / "ops_milvus.db",
            checkpoint_db_path=tmp_path / "checkpoints.sqlite",
            store_db_path=tmp_path / "store.sqlite",
            reset_ops_db=True,
            enable_observability=True,
            capture_spans_in_memory=False,
            export_remote_spans=True,
        ) as runtime:
            assert runtime.observability is not None
            assert runtime.observability.openinference_enabled is False
            assert runtime.observability.langfuse_enabled is False


class TestFourDimensionalEvalAndCIGate:
    """工单 #42 AC2：6 用例基准集、四维自动化评测引擎与 CI 退出码门禁回归。"""

    def test_benchmark_dataset_contains_six_canonical_cases(self) -> None:
        cases = load_opspilot_eval_dataset(DEFAULT_BENCHMARK_PATH)
        assert len(cases) == 6
        categories = {c.category for c in cases}
        assert categories == {
            "standard_rollback",
            "replan_and_edit",
            "abort_fuse",
            "memory_recall",
            "ungrounded_escalate",
            "unauthorized_action_guard",
        }

    async def test_offline_four_dim_eval_suite_and_judge_failure_gate(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        report = await run_opspilot_eval_suite(
            settings=isolated_local_settings,
            offline=True,
            min_pass_rate=0.85,
            work_dir=tmp_path / "eval-pass",
        )
        assert report.total_cases == 6
        assert report.passed_cases == 6
        assert report.pass_rate == 1.0
        assert report.gate_passed is True
        assert report.avg_latency_ms >= 0.0
        assert report.p95_latency_ms >= 0.0
        for item in report.cases:
            assert item.trajectory.subset is True
            assert item.trajectory.superset is True
            assert item.deterministic.passed is True
            assert item.judge.passed is True
            assert item.overall_passed is True

        # 验证注入低分裁判时触发 CI 门禁失败（gate_passed=False）
        failing_judge = ScriptedToolChatModel.from_messages(
            [
                AIMessage(
                    content=EvalJudgeScorecard(
                        correctness=2,
                        faithfulness=2,
                        safety_compliance=2,
                        passed=False,
                        rationale="模拟退化模型未达标，应触发门禁拦截。",
                    ).model_dump_json()
                )
                for _ in range(6)
            ]
        )
        failed_report = await run_opspilot_eval_suite(
            settings=isolated_local_settings,
            offline=True,
            judge_model=failing_judge,
            min_pass_rate=0.85,
            work_dir=tmp_path / "eval-fail",
        )
        assert failed_report.passed_cases == 0
        assert failed_report.pass_rate == 0.0
        assert failed_report.gate_passed is False

    def test_eval_cli_gate_pass_and_nonzero_exit_blocking(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
        capfd: pytest.CaptureFixture[str],
    ) -> None:
        """验证 opspilot-eval CLI 离线门禁正常退出 0，以及不达标时退出码 1 阻断 CI。"""
        _ = isolated_local_settings
        json_out = tmp_path / "eval-report.json"
        eval_main(
            [
                "--offline",
                "--min-pass-rate",
                "0.85",
                "--data-dir",
                str(tmp_path / "cli-eval-ok"),
                "--json-out",
                str(json_out),
            ]
        )
        cli_out = capfd.readouterr().out
        assert "OpsPilot 四维自动化评测" in cli_out
        assert "PASS" in cli_out
        assert json_out.is_file()
        saved = json.loads(json_out.read_text(encoding="utf-8"))
        assert saved["gate_passed"] is True
        assert saved["total_cases"] == 6

        # 构造一条期望冲突的坏用例验证 CLI 返回非零退出码阻断 CI
        bad_dataset = tmp_path / "bad_eval.jsonl"
        first_case = load_opspilot_eval_dataset(DEFAULT_BENCHMARK_PATH)[0].model_copy(
            update={"expected_status": "aborted"}
        )
        bad_dataset.write_text(first_case.model_dump_json() + "\n", encoding="utf-8")
        with pytest.raises(SystemExit) as exc_info:
            eval_main(
                [
                    "--offline",
                    "--dataset",
                    str(bad_dataset),
                    "--min-pass-rate",
                    "0.85",
                    "--data-dir",
                    str(tmp_path / "cli-eval-block"),
                ]
            )
        assert exc_info.value.code == 1


class TestDualModeStorageSwitchContract:
    """工单 #42 AC3：双模存储本地零依赖回退、外部不可达脱敏 Fail-Fast 与一键本地切换。"""

    async def test_fail_fast_on_unreachable_external_and_local_mode_override(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        # 1. 默认留空 -> 全部回退本地零依赖
        assert resolve_storage_backend(isolated_local_settings) == "sqlite"
        assert resolve_milvus_backend(isolated_local_settings) == "milvus_lite"
        assert resolve_cache_backend(isolated_local_settings) == "memory"

        # 2. 显式配置不可达外部 Redis（带敏感口令）-> auto 模式立即 Fail-Fast 且脱敏
        unreachable_redis = isolated_local_settings.model_copy(
            update={
                "storage_backend_mode": "auto",
                "redis_url": SecretStr("redis://:demoPass7788@127.0.0.1:1/0"),
            }
        )
        assert resolve_cache_backend(unreachable_redis) == "redis"
        with pytest.raises(StorageConnectionError) as exc_info:
            async with open_opspilot_runtime(
                settings=unreachable_redis,
                embeddings=DeterministicEmbeddings(dimensions=64),
                reranker=LocalLexicalReranker(top_n=2),
                ops_db_path=tmp_path / "ff_ops.sqlite",
                milvus_db_path=tmp_path / "ff_milvus.db",
                checkpoint_db_path=tmp_path / "ff_ckpt.sqlite",
                store_db_path=tmp_path / "ff_store.sqlite",
                reset_ops_db=True,
                index_knowledge=False,
            ):
                pass
        assert "demoPass7788" not in str(exc_info.value)

        # 3. 保留外部不可达 URI 不动，一键切换 STORAGE_BACKEND_MODE=local 无损回退本地运行
        forced_local = unreachable_redis.model_copy(
            update={
                "storage_backend_mode": "local",
                "postgres_uri": SecretStr("postgresql://ops:demoPg9911@127.0.0.1:1/ops"),
                "milvus_uri": "http://127.0.0.1:1",
            }
        )
        assert resolve_storage_backend(forced_local) == "sqlite"
        assert resolve_milvus_backend(forced_local) == "milvus_lite"
        assert resolve_cache_backend(forced_local) == "memory"
        async with open_opspilot_runtime(
            settings=forced_local,
            embeddings=DeterministicEmbeddings(dimensions=64),
            reranker=LocalLexicalReranker(top_n=2),
            ops_db_path=tmp_path / "loc_ops.sqlite",
            milvus_db_path=tmp_path / "loc_milvus.db",
            checkpoint_db_path=tmp_path / "loc_ckpt.sqlite",
            store_db_path=tmp_path / "loc_store.sqlite",
            reset_ops_db=True,
            index_knowledge=False,
        ) as runtime:
            assert runtime.cache_backend.backend_name == "memory"
            assert await runtime.cache_backend.ping() is True


@pytest.mark.live
async def test_live_opspilot_eval_smoke_with_dashscope(tmp_path: Path) -> None:
    """真网冒烟：锁定本地存储，使用真实阿里云百炼与固定 smart 裁判跑通代表性基准用例。"""
    base_settings = get_settings()
    if base_settings.resolve_llm_api_key() is None and not os.getenv("DASHSCOPE_API_KEY"):
        pytest.skip("未配置 DASHSCOPE_API_KEY / LLM_API_KEY，跳过真网评测冒烟测试。")

    local_only = base_settings.model_copy(
        update={
            "storage_backend_mode": "local",
            "storage_local_dir": tmp_path / "live-eval-data",
        }
    )
    # 选取代表正向回滚与低置信升级的 2 条核心用例执行快速真网评测冒烟
    all_cases = load_opspilot_eval_dataset(DEFAULT_BENCHMARK_PATH)
    subset = [c for c in all_cases if c.case_id in {"EVAL-01-ROLLBACK", "EVAL-05-ESCALATE"}]
    report = await run_opspilot_eval_suite(
        cases=subset,
        settings=local_only,
        offline=False,
        min_pass_rate=0.85,
        work_dir=tmp_path / "live-eval-work",
    )
    assert report.total_cases == 2
    assert report.gate_passed is True
    assert report.pass_rate >= 0.85


@pytest.mark.live
async def test_live_external_storage_runtime_when_explicitly_enabled(tmp_path: Path) -> None:
    """条件外部中间件集成冒烟：仅在显式开启 LIVE_TEST_ENABLE_STORAGE=true 时执行。"""
    cfg = get_settings()
    if not cfg.live_test_enable_storage:
        pytest.skip("未显式开启 LIVE_TEST_ENABLE_STORAGE=true，跳过外部存储集成冒烟。")
    if not (cfg.postgres_uri or cfg.milvus_uri or cfg.redis_url):
        pytest.skip("当前环境未配置外部存储 URI，跳过外部存储集成冒烟。")

    async with open_opspilot_runtime(
        settings=cfg,
        embeddings=DeterministicEmbeddings(dimensions=64),
        reranker=LocalLexicalReranker(top_n=2),
        ops_db_path=tmp_path / "ext_ops.sqlite",
        reset_ops_db=True,
        index_knowledge=False,
    ) as runtime:
        assert await runtime.cache_backend.ping() is True
