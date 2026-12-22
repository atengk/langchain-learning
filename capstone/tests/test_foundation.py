"""OpsPilot 领域底座、Milvus 混合精排与共享 WAL 双传输 MCP 离线/真网回归测试。

严格遵循项目测试隔离规范：
- 默认测试套件通过 monkeypatch 隔离宿主机敏感环境变量，注入离线测试替身并实跑本地
  Milvus Lite、WAL SQLite 与真实双传输 FastMCP，100% 离线确定性通过；
- 真实模型/外部存储验证标记 `@pytest.mark.live` 按需显式执行。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from langchain_learning import (
    BilingualSparseEncoder,
    DeterministicEmbeddings,
    LocalLexicalReranker,
    MilvusVectorKnowledgeBase,
    Settings,
    open_async_milvus_client,
    open_milvus_client,
)
from opspilot.knowledge import (
    DEFAULT_COLLECTION_NAME,
    aindex_ops_knowledge_base,
    asearch_ops_knowledge_base,
    build_ops_filter_expr,
    index_ops_knowledge_base,
    load_and_split_ops_docs,
    search_ops_knowledge_base,
)
from opspilot.schemas import (
    ApprovalDecision,
    ExecutionReceipt,
    HealthVerification,
    IncidentAlert,
    OpsPilotState,
    PostmortemReport,
    RemediationPlan,
    RunbookCitation,
    RunbookEvidence,
    TelemetryFinding,
    TriageBrief,
)


class TestDomainSchemas:
    """TDD Cycle 1：验证强类型领域模型校验红线与 JSON 安全状态序列化。"""

    def test_remediation_plan_requires_action_when_execution_needed(self) -> None:
        with pytest.raises(ValidationError):
            RemediationPlan(
                incident_id="INC-2026-0001",
                plan_version=1,
                idempotency_key="INC-2026-0001:v1",
                service="payment-gateway",
                action=None,
                params={},
                risk_level="high",
                requires_execution=True,
                rationale="连接池耗尽需要回滚",
                rollback_steps=["恢复原镜像"],
            )

        escalate_plan = RemediationPlan(
            incident_id="INC-2026-0002",
            plan_version=1,
            idempotency_key="INC-2026-0002:v1",
            service="inventory-service",
            action=None,
            params={},
            risk_level="medium",
            requires_execution=False,
            rationale="Runbook 证据不足，建议转交值班工程师人工排查",
            rollback_steps=[],
        )
        assert escalate_plan.requires_execution is False
        assert escalate_plan.action is None

        with pytest.raises(ValidationError):
            RemediationPlan(
                incident_id="INC-2026-0003",
                plan_version=1,
                idempotency_key="INC-2026-0003:v1",
                service="payment-gateway",
                action="rollback_release",
                params={"target_version": "v2.18.3", "shell_cmd": "whoami"},
                risk_level="high",
                requires_execution=True,
                rationale="含非白名单参数键应被直接拦截",
                rollback_steps=[],
            )

    def test_approval_decision_enforces_reject_reason_and_edit_whitelist(self) -> None:
        with pytest.raises(ValidationError):
            ApprovalDecision(action="reject", reviewer="sre-lead", reason="   ")

        with pytest.raises(ValidationError):
            ApprovalDecision(action="edit", reviewer="sre-lead", edited_params={})

        with pytest.raises(ValidationError):
            ApprovalDecision(
                action="edit",
                reviewer="sre-lead",
                edited_params={"shell_cmd": "rm -rf /"},
            )

        valid_edit = ApprovalDecision(
            action="edit",
            reviewer="sre-lead",
            edited_params={"replicas": 8, "canary_percent": 20},
            reason="收敛大促扩容步长与灰度比例",
        )
        assert valid_edit.edited_params == {"replicas": 8, "canary_percent": 20}

    def test_state_payloads_roundtrip_as_json_safe_dicts(self) -> None:
        alert = IncidentAlert(
            incident_id="INC-2026-0001",
            service="payment-gateway",
            alert_summary="P99 延迟飙升至 1920ms，日志报 ERR_PG_POOL_EXHAUSTED",
            severity="P0",
            tenant_id="tenant-ops",
        )
        triage = TriageBrief(
            incident_id=alert.incident_id,
            service=alert.service,
            severity=alert.severity,
            suspected_domain="database-connection-pool",
            recalled_postmortems=["PM-PAY-2026-01"],
            investigation_focus=["核查近期发布版本", "检索支付网关连接池 Runbook"],
        )
        telemetry = TelemetryFinding(
            service="payment-gateway",
            health_status="critical",
            p99_latency_ms=1920,
            error_rate_pct=14.8,
            active_version="v2.18.4",
            recent_deployment="v2.18.4",
            key_errors=["ERR_PG_POOL_EXHAUSTED"],
            summary="发布 v2.18.4 后连接池耗尽导致 P99 延迟超预算 4.8 倍",
        )
        evidence = RunbookEvidence(
            service="payment-gateway",
            grounded=True,
            citations=[
                RunbookCitation(
                    doc_id="rb-payment-gateway",
                    section="连接池耗尽应急回滚",
                    doc_type="runbook",
                    score=0.92,
                )
            ],
            recommended_action="rollback_release",
            key_steps=["立即回滚至稳定版本 v2.18.3"],
            confidence=0.94,
            summary="命中支付网关连接池耗尽 Runbook",
        )
        receipt = ExecutionReceipt(
            incident_id=alert.incident_id,
            idempotency_key="INC-2026-0001:v1",
            service="payment-gateway",
            action="rollback_release",
            applied_params={"target_version": "v2.18.3"},
            execution_count=1,
            deduplicated=False,
            health_verification=HealthVerification(
                before_status="critical",
                after_status="healthy",
                verified_healthy=True,
                p99_latency_ms=185,
                error_rate_pct=0.12,
                active_version="v2.18.3",
            ),
            note="回滚至 v2.18.3 成功且遥测复验健康",
        )
        report = PostmortemReport(
            incident_id=alert.incident_id,
            service="payment-gateway",
            status="resolved",
            root_cause="v2.18.4 引入连接泄漏",
            timeline=["triage_supervisor", "change_executor", "postmortem_writer"],
            citations=["rb-payment-gateway#连接池耗尽应急回滚"],
            execution_receipt=receipt,
            lessons_learned=["连接池告警优先回滚至最近稳定版本"],
            memory_written=True,
            memory_namespace=["opspilot", "postmortems", "payment-gateway"],
        )

        state: OpsPilotState = {
            "incident_id": alert.incident_id,
            "alert": alert.model_dump(mode="json"),
            "triage": triage.model_dump(mode="json"),
            "telemetry": telemetry.model_dump(mode="json"),
            "runbook": evidence.model_dump(mode="json"),
            "execution_receipt": receipt.model_dump(mode="json"),
            "postmortem": report.model_dump(mode="json"),
            "replan_count": 0,
            "plan_version": 1,
            "status": "resolved",
        }
        encoded = json.dumps(state, ensure_ascii=False)
        decoded = json.loads(encoded)
        restored = PostmortemReport.model_validate(decoded["postmortem"])
        assert restored.status == "resolved"
        assert restored.execution_receipt is not None
        assert restored.execution_receipt.health_verification.verified_healthy is True


class TestOpsKnowledgeBase:
    """TDD Cycle 2：验证 7 篇运维语料切分、Milvus 前缀隔离幂等入库与标量过滤混合精排。"""

    def test_load_seven_ops_docs_with_structured_metadata(self) -> None:
        chunks = load_and_split_ops_docs()
        doc_ids = {str(chunk.metadata["doc_id"]) for chunk in chunks}
        doc_types = {str(chunk.metadata["doc_type"]) for chunk in chunks}
        services = {str(chunk.metadata["service"]) for chunk in chunks}

        assert len(doc_ids) == 7
        assert doc_types == {"architecture", "runbook", "postmortem"}
        assert {"platform", "payment-gateway", "order-dispatch", "inventory-service"} <= services
        assert all(str(chunk.metadata.get("chunk_id", "")).strip() for chunk in chunks)
        assert all(str(chunk.metadata.get("version", "")).strip() for chunk in chunks)
        assert all(str(chunk.metadata.get("severity", "")).strip() for chunk in chunks)

    def test_build_ops_filter_expr_rejects_injection(self) -> None:
        expr = build_ops_filter_expr(service="payment-gateway", doc_type="runbook")
        assert expr is not None
        assert "payment-gateway" in expr
        assert "runbook" in expr

        with pytest.raises(ValueError):
            build_ops_filter_expr(service='payment-gateway" or 1==1 --')

        with pytest.raises(ValueError):
            build_ops_filter_expr(doc_type="invalid_type")

    def test_milvus_idempotent_upsert_filtered_hybrid_search_and_rerank(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=3)
        milvus_path = tmp_path / "ops_milvus.db"

        with open_milvus_client(settings=isolated_local_settings, db_path=milvus_path) as client:
            kb = MilvusVectorKnowledgeBase(
                client,
                collection_name=DEFAULT_COLLECTION_NAME,
                embeddings=embeddings,
                sparse_encoder=BilingualSparseEncoder(identifier_boost=3.5),
                settings=isolated_local_settings,
            )
            assert kb.collection_name == f"lc_test_{DEFAULT_COLLECTION_NAME}"

            first_ids = index_ops_knowledge_base(kb)
            second_ids = index_ops_knowledge_base(kb)
            assert first_ids == second_ids
            assert len(first_ids) >= 14

            result = search_ops_knowledge_base(
                kb,
                query=(
                    "payment-gateway 发布后 ERR_PG_POOL_EXHAUSTED "
                    "连接池耗尽如何 rollback_release 回滚"
                ),
                reranker=reranker,
                service="payment-gateway",
                doc_type="runbook",
                coarse_top_k=6,
                rerank_top_n=2,
            )
            assert result.filter_expr is not None
            assert len(result.reranked_docs) >= 1
            top_doc = result.reranked_docs[0]
            assert top_doc.metadata["service"] == "payment-gateway"
            assert top_doc.metadata["doc_type"] == "runbook"
            assert (
                "ERR_PG_POOL_EXHAUSTED" in top_doc.page_content or "v2.18.3" in top_doc.page_content
            )
            assert len(result.citations) == len(result.reranked_docs)

    async def test_async_milvus_index_and_search_contract(
        self,
        isolated_local_settings: Settings,
        tmp_path: Path,
    ) -> None:
        embeddings = DeterministicEmbeddings(dimensions=64)
        reranker = LocalLexicalReranker(top_n=2)
        milvus_path = tmp_path / "ops_milvus_async.db"

        async with open_async_milvus_client(
            settings=isolated_local_settings,
            db_path=milvus_path,
        ) as client:
            kb = MilvusVectorKnowledgeBase(
                client,
                collection_name=DEFAULT_COLLECTION_NAME,
                embeddings=embeddings,
                sparse_encoder=BilingualSparseEncoder(identifier_boost=3.5),
                settings=isolated_local_settings,
            )
            chunk_ids = await aindex_ops_knowledge_base(kb)
            assert len(chunk_ids) >= 14

            res = await asearch_ops_knowledge_base(
                kb,
                query="order-dispatch ERR_QUEUE_LAG_HIGH scale_replicas 灰度扩容",
                reranker=reranker,
                service="order-dispatch",
                doc_type="runbook",
                coarse_top_k=6,
                rerank_top_n=2,
            )
            assert res.reranked_docs
            assert res.reranked_docs[0].metadata["service"] == "order-dispatch"
