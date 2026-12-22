"""Lab 04 自动化 PR 变更审查与分级修复状态机的离线确定性测试与真网冒烟测试。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage

from lab_04_stategraph_routing import (
    FixPatch,
    ReviewerDecision,
    build_pr_review_graph,
    run_pr_review,
)
from langchain_learning.config import get_settings
from langchain_learning.testing import ScriptedToolChatModel


def test_clean_pr_skips_security_auditor_and_approves_directly() -> None:
    """验证无隐患 PR 经静态扫描条件边直通 llm_reviewer，0 次修复直接通过。"""
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=ReviewerDecision(
                    action="approve",
                    rationale="变更仅补充参数化查询与显式超时配置，无安全与质量隐患。",
                    blocking_issues=[],
                ).model_dump_json()
            )
        ]
    )

    report = run_pr_review(scenario="clean", model=model)

    assert report.verdict == "approved"
    assert report.circuit_broken is False
    assert report.revision_count == 0
    assert report.total_findings == []
    assert report.remaining_findings == []
    assert any("static_scanner" in entry for entry in report.audit_log)
    assert not any("security_auditor" in entry for entry in report.audit_log)
    assert any("approve_pr" in entry for entry in report.audit_log)
    assert len(model.invocations) == 1


def test_autofix_pr_loops_through_security_auditor_command_fixer_and_accumulates_findings() -> None:
    """验证高危可修复 PR 触发安全审计条件边 -> Command 跳转修复 -> Reducer 累计历史 -> 复审通过。"""
    patched_diff = """\
--- a/services/order_repo.py
+++ b/services/order_repo.py
@@ -12,6 +12,7 @@ def fetch_orders_by_status(cursor, status: str, webhook_url: str):
-    sql = f"SELECT id, status FROM orders WHERE status = '{status}'"
-    cursor.execute(sql)
-    resp = requests.get(webhook_url)
+    sql = "SELECT id, status FROM orders WHERE status = %s"
+    cursor.execute(sql, (status,))
+    resp = requests.get(webhook_url, timeout=5)
     return cursor.fetchall(), resp.status_code
"""
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=ReviewerDecision(
                    action="request_fix",
                    rationale="存在 SQL 拼接注入风险与缺失 HTTP 超时参数，需交由 auto_fixer 修复。",
                    blocking_issues=["SEC-SQLI", "QUAL-TIMEOUT"],
                ).model_dump_json()
            ),
            AIMessage(
                content=FixPatch(
                    patched_diff=patched_diff,
                    change_summary="改为参数化 SQL 查询并为 requests.get 补齐 timeout=5。",
                ).model_dump_json()
            ),
            AIMessage(
                content=ReviewerDecision(
                    action="approve",
                    rationale="复审确认 SQL 注入与超时隐患均已消除，允许合并。",
                    blocking_issues=[],
                ).model_dump_json()
            ),
        ]
    )

    report = run_pr_review(scenario="autofix", model=model, max_revisions=2)

    assert report.verdict == "approved"
    assert report.circuit_broken is False
    assert report.revision_count == 1
    assert report.remaining_findings == []
    # Reducer 必须保留第 1 轮检出的全部历史发现，不能因第 2 轮清零而被覆写
    finding_rules = {f.rule_id for f in report.total_findings}
    assert "SEC-SQLI" in finding_rules
    assert "QUAL-TIMEOUT" in finding_rules
    assert any("security_auditor" in entry for entry in report.audit_log)
    assert any("auto_fixer" in entry for entry in report.audit_log)
    assert any("approve_pr" in entry for entry in report.audit_log)
    assert "timeout=5" in report.final_diff


def test_circuit_break_pr_trips_breaker_at_max_revisions_and_escalates() -> None:
    """验证顽固高危漏洞经 max_revisions 次修复仍未消除时触发循环熔断，强制升级人工审批。"""
    unresolved_patch = """\
--- a/services/finance_export.py
+++ b/services/finance_export.py
@@ -1,6 +1,7 @@
 # ALLOWED-EXPORT-API: legacy_export_client
 def export_ledger(tenant_id: str, sql_expr: str):
+    # 仅补充日志注释，但受限于旧版 SDK 仍调用裸 SQL 接口
     return legacy_export_client.query_raw(sql_expr)
"""
    model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=ReviewerDecision(
                    action="request_fix",
                    rationale="第 1 轮检出高危裸 SQL 导出接口，尝试自动修复。",
                    blocking_issues=["SEC-RAW-EXPORT"],
                ).model_dump_json()
            ),
            AIMessage(
                content=FixPatch(
                    patched_diff=unresolved_patch,
                    change_summary="受限于依赖约束仅添加审计注释。",
                ).model_dump_json()
            ),
            AIMessage(
                content=ReviewerDecision(
                    action="request_fix",
                    rationale="第 2 轮隐患仍存在，再次尝试修复。",
                    blocking_issues=["SEC-RAW-EXPORT"],
                ).model_dump_json()
            ),
            AIMessage(
                content=FixPatch(
                    patched_diff=unresolved_patch,
                    change_summary="仍无法在不引入新依赖的前提下替换旧 SDK。",
                ).model_dump_json()
            ),
            AIMessage(
                content=ReviewerDecision(
                    action="request_fix",
                    rationale="隐患仍未消除，继续请求修复（应被熔断器拦截转入人工升级）。",
                    blocking_issues=["SEC-RAW-EXPORT"],
                ).model_dump_json()
            ),
        ]
    )

    report = run_pr_review(scenario="circuit-break", model=model, max_revisions=2)

    assert report.verdict == "escalated"
    assert report.circuit_broken is True
    assert report.revision_count == 2
    assert len(report.remaining_findings) >= 1
    # 3 轮扫描累计发现应通过 operator.add 持续累加
    raw_export_hits = [f for f in report.total_findings if f.rule_id == "SEC-RAW-EXPORT"]
    assert len(raw_export_hits) >= 3
    assert any("熔断" in entry for entry in report.audit_log)
    assert any("escalate_pr" in entry for entry in report.audit_log)


def test_compiled_graph_exposes_all_command_and_conditional_edges_in_mermaid() -> None:
    """验证 Command[Literal[...]] 类型注解使编译后的状态机图完整导出全部动态目标边。"""
    model = ScriptedToolChatModel.from_messages([])
    graph = build_pr_review_graph(model=model)
    drawable = graph.get_graph()
    edges = {(edge.source, edge.target) for edge in drawable.edges}

    assert ("static_scanner", "security_auditor") in edges
    assert ("static_scanner", "llm_reviewer") in edges
    assert ("llm_reviewer", "auto_fixer") in edges
    assert ("llm_reviewer", "approve_pr") in edges
    assert ("llm_reviewer", "escalate_pr") in edges
    assert ("auto_fixer", "static_scanner") in edges


def test_security_guard_and_request_fix_breaker_boundaries() -> None:
    """验证未解缺陷拦截误放行、无静态缺陷但 request_fix 达上限同样熔断、以及非法参数报错。"""
    # 1. 有静态缺陷时模型误返回 approve -> 达上限直接熔断升级，绝不放行
    rubber_stamp_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=ReviewerDecision(
                    action="approve",
                    rationale="误判为可直接合并。",
                    blocking_issues=[],
                ).model_dump_json()
            )
        ]
    )
    blocked = run_pr_review(scenario="autofix", model=rubber_stamp_model, max_revisions=0)
    assert blocked.verdict == "escalated"
    assert blocked.circuit_broken is True

    # 2. 静态扫描无缺陷但模型坚持 request_fix 且已达 max_revisions -> 同样触发循环熔断，绝不穿透放行
    extra_fix_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=ReviewerDecision(
                    action="request_fix",
                    rationale="逻辑仍有边界条件需重构。",
                    blocking_issues=["LOGIC-EDGE"],
                ).model_dump_json()
            )
        ]
    )
    breaker_on_clean = run_pr_review(scenario="clean", model=extra_fix_model, max_revisions=0)
    assert breaker_on_clean.verdict == "escalated"
    assert breaker_on_clean.circuit_broken is True

    # 3. 未达上限但模型显式要求 escalate -> 尊重人工升级决定且不误标为循环熔断
    early_escalate_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=ReviewerDecision(
                    action="escalate",
                    rationale="命中受保护模块高危红线，直接升级人工审批。",
                    blocking_issues=["SEC-RAW-EXPORT"],
                ).model_dump_json()
            )
        ]
    )
    early_escalated = run_pr_review(
        scenario="circuit-break",
        model=early_escalate_model,
        max_revisions=2,
    )
    assert early_escalated.verdict == "escalated"
    assert early_escalated.circuit_broken is False
    assert early_escalated.revision_count == 0

    with pytest.raises(ValueError, match="max_revisions"):
        run_pr_review(scenario="clean", model=rubber_stamp_model, max_revisions=-1)


@pytest.mark.live
def test_live_dashscope_autofix_and_circuit_break_smoke() -> None:
    """阿里云百炼 qwen3.8-flash 端到端真网冒烟测试（无密钥自动跳过）。"""
    settings = get_settings()
    if not settings.resolve_llm_api_key():
        pytest.skip("未配置 DASHSCOPE_API_KEY / LLM_API_KEY，跳过真网冒烟。")

    clean_report = run_pr_review(scenario="clean", tier="fast")
    assert clean_report.verdict == "approved"
    assert clean_report.revision_count == 0

    autofix_report = run_pr_review(scenario="autofix", tier="fast", max_revisions=2)
    assert autofix_report.verdict == "approved"
    assert autofix_report.revision_count >= 1

    breaker_report = run_pr_review(scenario="circuit-break", tier="fast", max_revisions=2)
    assert breaker_report.verdict == "escalated"
    assert len(breaker_report.remaining_findings) >= 1
    assert breaker_report.revision_count <= 2
    if breaker_report.revision_count == 2:
        assert breaker_report.circuit_broken is True
