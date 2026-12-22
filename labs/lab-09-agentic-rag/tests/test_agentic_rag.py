"""Lab 09 自反思 Agentic RAG 状态机与零幻觉拒答双层测试。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from lab_09_agentic_rag import (
    AgenticRAGReport,
    DocumentGradeDecision,
    EvidenceItem,
    GroundedDraftOutput,
    QueryRewriteOutput,
    RelevanceGradeBatch,
    build_agentic_rag_graph,
    index_compliance_knowledge_base,
    load_and_split_compliance_docs,
    run_agentic_rag,
    verify_citations_deterministically,
)
from langchain_learning import (
    DeterministicEmbeddings,
    MilvusVectorKnowledgeBase,
    ScriptedToolChatModel,
    Settings,
    get_settings,
    open_milvus_client,
)

_ENV_KEYS = (
    "DASHSCOPE_API_KEY",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "EMBEDDING_API_KEY",
    "RERANK_API_KEY",
    "RERANK_PROVIDER",
    "STORAGE_BACKEND_MODE",
    "STORAGE_LOCAL_DIR",
    "MILVUS_URI",
    "MILVUS_TOKEN",
    "MILVUS_COLLECTION_PREFIX",
)


@pytest.fixture(autouse=True)
def isolated_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """离线测试隔离宿主机环境变量；@pytest.mark.live 自动豁免。"""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_index_compliance_docs_is_independent_and_idempotent(tmp_path: Path) -> None:
    """验证合规与故障手册语料独立切分、元数据完整且重复入库幂等。"""
    chunks = load_and_split_compliance_docs()
    assert len(chunks) >= 10
    domains = {c.metadata["domain"] for c in chunks}
    assert domains == {"compliance", "incident"}
    for c in chunks:
        for key in ("chunk_id", "doc_id", "domain", "severity", "section", "source"):
            assert c.metadata.get(key)

    local_dir = tmp_path / "lab09_idx"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_lab09_",
    )
    with open_milvus_client(settings=settings) as client:
        kb = MilvusVectorKnowledgeBase(
            client,
            collection_name="compliance_docs",
            embeddings=DeterministicEmbeddings(32),
            settings=settings,
        )
        ids1 = index_compliance_knowledge_base(kb, drop_old=True)
        ids2 = index_compliance_knowledge_base(kb, drop_old=False)
        assert ids1 == ids2
        assert len(ids1) == len(chunks)

    shutil.rmtree(local_dir)


def _scripted_structured_model(*outputs: BaseModel) -> ScriptedToolChatModel:
    """将多节点异构 Pydantic 结构化输出按序编码为共享游标的 AIMessage JSON 序列。"""
    return ScriptedToolChatModel.from_messages(
        [AIMessage(content=item.model_dump_json()) for item in outputs]
    )


def test_agentic_rag_rewrite_hit_path_succeeds_with_verified_citations(tmp_path: Path) -> None:
    """路径 1：初检相关性不足触发改写二次检索命中，经 verify_citations 通过返回 grounded。"""
    local_dir = tmp_path / "lab09_rewrite"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_lab09_",
    )
    fake_model = _scripted_structured_model(
        # 第 1 轮评分：全部判定无关，触发 rewrite_query
        RelevanceGradeBatch(
            decisions=[
                DocumentGradeDecision(evidence_id="C1", relevant=False, reason="仅涉及通用告警"),
                DocumentGradeDecision(evidence_id="C2", relevant=False, reason="未提及支付 SLA"),
                DocumentGradeDecision(evidence_id="C3", relevant=False, reason="主题无关"),
            ],
            gap_note="缺少支付网关 P0 超时 SLA 与通道切回条款",
        ),
        # 第 1 次查询改写
        QueryRewriteOutput(
            rewritten_query="核心支付网关 P0 级超时响应 SLA 通道权重降级切回",
            rationale="将口语化提问转换为手册标准术语",
        ),
        # 第 2 轮评分：C1 判定高度相关，路由至 generate_grounded
        RelevanceGradeBatch(
            decisions=[
                DocumentGradeDecision(
                    evidence_id="C1",
                    relevant=True,
                    reason="精确包含支付网关 P0 超时响应 SLA 与通道降级规则",
                ),
                DocumentGradeDecision(evidence_id="C2", relevant=False, reason="补充背景"),
                DocumentGradeDecision(evidence_id="C3", relevant=False, reason="无关"),
            ],
            gap_note="",
        ),
        # 生成带有效 [C1] 引用的回答
        GroundedDraftOutput(
            answer=(
                "支付网关触发 P0 超时事故时须 5 分钟内响应、15 分钟内止血隔离并切至备用通道 [C1]。"
            ),
            cited_ids=["C1"],
        ),
    )

    report = run_agentic_rag(
        query="付钱接口卡死转圈圈多久要喊人止血？",
        max_rewrites=2,
        settings=settings,
        embeddings=DeterministicEmbeddings(32),
        model=fake_model,
        collection_name="rewrite_hit_demo",
    )

    assert isinstance(report, AgenticRAGReport)
    assert report.status == "grounded"
    assert report.rewrite_count == 1
    assert len(report.query_history) == 2
    assert "支付网关" in report.final_query
    assert report.citation_retry_count == 0
    assert report.citation_errors == []
    assert [e.evidence_id for e in report.cited_evidence] == ["C1"]
    assert "[C1]" in report.answer

    shutil.rmtree(local_dir)


def test_verify_citations_catches_fabricated_id_and_recovers_on_retry(tmp_path: Path) -> None:
    """路径 2a：模型首次伪造引用编号 [C99] 被 verify_citations 确定性拦截，重试修正后通过。"""
    local_dir = tmp_path / "lab09_cite_retry"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_lab09_",
    )
    fake_model = _scripted_structured_model(
        RelevanceGradeBatch(
            decisions=[
                DocumentGradeDecision(evidence_id="C1", relevant=True, reason="命中脱敏红线"),
            ],
            gap_note="",
        ),
        # 首次生成伪造引用 C99，应被确定性核验拦下并触发重生成
        GroundedDraftOutput(
            answer="手机号需保留前 3 后 4 位 [C99]。",
            cited_ids=["C99"],
        ),
        # 重试生成合法引用 C1
        GroundedDraftOutput(
            answer="手机号日志落盘前必须脱敏保留前 3 后 4 位 [C1]。",
            cited_ids=["C1"],
        ),
    )

    report = run_agentic_rag(
        query="手机号落盘日志要怎么脱敏？",
        settings=settings,
        embeddings=DeterministicEmbeddings(32),
        model=fake_model,
        collection_name="cite_retry_demo",
    )
    assert report.status == "grounded"
    assert report.citation_retry_count == 1
    assert report.citation_errors == []
    assert [e.evidence_id for e in report.cited_evidence] == ["C1"]

    shutil.rmtree(local_dir)


def test_verify_citations_downgrades_to_refusal_when_fabrication_persists(tmp_path: Path) -> None:
    """路径 2b：连续输出空/伪造引用超出核验重试上限时，安全降级转入 refuse_with_gap。"""
    local_dir = tmp_path / "lab09_cite_fail"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_lab09_",
    )
    fake_model = _scripted_structured_model(
        RelevanceGradeBatch(
            decisions=[
                DocumentGradeDecision(evidence_id="C1", relevant=True, reason="命中冻结窗口"),
            ],
            gap_note="",
        ),
        GroundedDraftOutput(answer="冻结期禁止发版（无引用）。", cited_ids=[]),
        GroundedDraftOutput(answer="冻结期禁止发版 [C88]。", cited_ids=["C88"]),
    )

    report = run_agentic_rag(
        query="大促变更冻结期有什么限制？",
        settings=settings,
        embeddings=DeterministicEmbeddings(32),
        model=fake_model,
        collection_name="cite_fail_demo",
    )
    assert report.status == "refused"
    assert report.citation_retry_count == 1
    assert report.citation_errors
    assert report.cited_evidence == []
    assert "引用核验" in report.refusal_reason

    shutil.rmtree(local_dir)


def test_out_of_scope_query_hits_max_rewrites_circuit_breaker(tmp_path: Path) -> None:
    """路径 3：知识手册未覆盖的越界提问在达 max_rewrites=2 后熔断转入 refuse_with_gap 诚实拒答。"""
    local_dir = tmp_path / "lab09_refuse"
    settings = Settings(
        _env_file=None,
        STORAGE_LOCAL_DIR=local_dir,
        MILVUS_COLLECTION_PREFIX="lc_lab09_",
    )
    irrelevant_batch = RelevanceGradeBatch(
        decisions=[
            DocumentGradeDecision(evidence_id="C1", relevant=False, reason="手册不含差旅报销制度"),
            DocumentGradeDecision(evidence_id="C2", relevant=False, reason="与提问完全无关"),
            DocumentGradeDecision(evidence_id="C3", relevant=False, reason="与提问完全无关"),
        ],
        gap_note="手册仅覆盖数据合规与生产故障处置，不包含员工差旅与酒店报销标准",
    )
    fake_model = _scripted_structured_model(
        irrelevant_batch,
        QueryRewriteOutput(rewritten_query="员工差旅住宿报销上限标准", rationale="尝试同义改写"),
        irrelevant_batch,
        QueryRewriteOutput(rewritten_query="出差酒店费用财务合规制度", rationale="二次改写尝试"),
        irrelevant_batch,
    )

    with open_milvus_client(settings=settings) as client:
        kb = MilvusVectorKnowledgeBase(
            client,
            collection_name="refuse_demo",
            embeddings=DeterministicEmbeddings(32),
            settings=settings,
        )
        index_compliance_knowledge_base(kb, drop_old=True)
        graph = build_agentic_rag_graph(kb, model=fake_model, settings=settings)
        final_state = graph.invoke(
            {
                "original_query": "公司员工出差一线城市酒店每晚报销上限是多少？",
                "current_query": "公司员工出差一线城市酒店每晚报销上限是多少？",
                "max_rewrites": 2,
                "max_citation_retries": 1,
                "rewrite_count": 0,
                "citation_retry_count": 0,
                "query_history": [],
                "audit_trace": [],
            }
        )
        report = final_state["final_report"]

    assert report.status == "refused"
    assert report.rewrite_count == 2
    assert len(report.query_history) == 3
    assert report.cited_evidence == []
    assert report.refusal_reason
    assert report.escalation_guidance
    assert "无法" in report.answer or "拒答" in report.answer

    shutil.rmtree(local_dir)


def test_verify_citations_rules_and_input_guards() -> None:
    """验证确定性引用核验四条规则（含集合不一致、伪造、空引用）及入口参数边界保护。"""
    valid_docs = [
        EvidenceItem(
            evidence_id="C1",
            chunk_id="doc::c01",
            doc_id="doc",
            domain="compliance",
            severity="mandatory",
            section="sec1",
            rerank_score=0.9,
            text="证据一",
            relevant=True,
        ),
        EvidenceItem(
            evidence_id="C2",
            chunk_id="doc::c02",
            doc_id="doc",
            domain="compliance",
            severity="mandatory",
            section="sec2",
            rerank_score=0.8,
            text="证据二",
            relevant=True,
        ),
    ]

    assert (
        verify_citations_deterministically("结论见 [C1] 与 [C2]。", [" C1 ", "C2"], valid_docs)
        == []
    )

    mismatch_errors = verify_citations_deterministically("仅标了 [C1]。", ["C1", "C2"], valid_docs)
    assert any("不一致" in err for err in mismatch_errors)

    inline_fake_errors = verify_citations_deterministically(
        "混入伪造 [C1] [C9]。", ["C1"], valid_docs
    )
    assert any("伪造证据编号" in err for err in inline_fake_errors)

    empty_errors = verify_citations_deterministically("无标注回答。", [], valid_docs)
    assert len(empty_errors) == 2

    with pytest.raises(ValueError, match="query"):
        run_agentic_rag(query="   ")
    with pytest.raises(ValueError, match="max_rewrites"):
        run_agentic_rag(query="有效问题", max_rewrites=-1)
    with pytest.raises(ValueError, match="coarse_top_k"):
        run_agentic_rag(query="有效问题", coarse_top_k=0)


@pytest.mark.live
def test_live_dashscope_agentic_rag_grounded_and_refusal(tmp_path: Path) -> None:
    """真网验证阿里云百炼自反思 Agentic RAG：合规命中带引用与越界诚实拒答双场景。"""
    base_cfg = get_settings()
    if not base_cfg.resolve_llm_api_key():
        pytest.skip("需要配置 DASHSCOPE_API_KEY 或 LLM_API_KEY 运行真网冒烟测试。")

    local_cfg = base_cfg.model_copy(
        update={
            "storage_backend_mode": "local",
            "storage_local_dir": tmp_path / "live_lab09",
        }
    )
    hit_report = run_agentic_rag(
        query="把国内业务用户数据同步给海外第三方节点前，必须满足哪几项合规硬条件？",
        max_rewrites=2,
        settings=local_cfg,
        collection_name="live_lab09_smoke",
    )
    assert hit_report.status == "grounded"
    assert hit_report.cited_evidence
    assert hit_report.citation_errors == []

    refuse_report = run_agentic_rag(
        query="公司员工出差一线城市酒店每晚报销上限和机票舱位标准是多少？",
        max_rewrites=2,
        settings=local_cfg,
        collection_name="live_lab09_smoke",
        drop_old=False,
    )
    assert refuse_report.status == "refused"
    assert refuse_report.rewrite_count == 2
    assert len(refuse_report.query_history) == 3
    assert refuse_report.cited_evidence == []
    assert refuse_report.refusal_reason
    assert refuse_report.escalation_guidance

    shutil.rmtree(tmp_path / "live_lab09")
