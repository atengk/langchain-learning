"""Lab 04 核心状态机：StateGraph、Reducer、条件边、Command 动态路由与循环熔断。

本模块演示两条互补的路由设计原则：
1. 确定性静态规则分流使用 `add_conditional_edges`（声明式、零模型成本）；
2. 审查节点内部既要写入状态又要决定下一跳时使用 `Command[Literal[...]]`（原子更新 + 路由），
   并内置 `revision_count >= max_revisions` 硬性循环熔断防线。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import re
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from lab_04_stategraph_routing.fixtures import get_pr_scenario
from lab_04_stategraph_routing.schemas import (
    FixPatch,
    PRReviewReport,
    PRReviewState,
    PRScenarioSample,
    ReviewerDecision,
    ReviewFinding,
    ScenarioName,
)
from langchain_learning.config import Settings
from langchain_learning.models import get_chat_model

_SQLI_PATTERN = re.compile(
    r"""(?:f["'].*\b(?:SELECT|UPDATE|DELETE|INSERT)\b.*\{"""
    r"""|\b(?:SELECT|UPDATE|DELETE|INSERT)\b.*(?:\+|%\s*\(|\.format\())""",
    re.IGNORECASE,
)
_HTTP_CALL_PATTERN = re.compile(r"\b(?:requests|httpx)\.(?:get|post|put|delete)\(([^)]*)\)")
_RAW_EXPORT_PATTERN = re.compile(r"\blegacy_export_client\.query_raw\(")
_PROTECTED_LEGACY_FILES = frozenset({"services/finance_export.py"})


# region static-rules
def _extract_active_code_lines(diff_text: str) -> list[str]:
    """过滤统一 Diff 中的删除行（`-`）与文件头，仅扫描变更后实际生效的代码行。"""
    active_lines: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith(("---", "+++", "@@")):
            continue
        if line.startswith("-"):
            continue
        active_lines.append(line[1:] if line.startswith("+") else line)
    return active_lines


def scan_diff_rules(
    diff_text: str,
    *,
    round_index: int,
    target_file: str = "",
) -> list[ReviewFinding]:
    """对变更代码执行零模型消耗的确定性安全与质量静态规则扫描。"""
    active_lines = _extract_active_code_lines(diff_text)
    active_body = "\n".join(active_lines)
    findings: list[ReviewFinding] = []

    if _SQLI_PATTERN.search(active_body):
        findings.append(
            ReviewFinding(
                rule_id="SEC-SQLI",
                severity="high",
                source="static_scanner",
                summary=(
                    "检测到 SQL 字符串拼接或 f-string 插值，存在 SQL 注入风险，请改为参数化查询。"
                ),
                round_index=round_index,
            )
        )

    if _RAW_EXPORT_PATTERN.search(active_body):
        findings.append(
            ReviewFinding(
                rule_id="SEC-RAW-EXPORT",
                severity="critical",
                source="static_scanner",
                summary=(
                    "检测到高危裸 SQL 导出调用 legacy_export_client.query_raw，"
                    "需升级安全白名单 SDK 或由架构安全团队人工审批。"
                ),
                round_index=round_index,
            )
        )
    elif target_file in _PROTECTED_LEGACY_FILES:
        findings.append(
            ReviewFinding(
                rule_id="SEC-CONTRACT-LOCK",
                severity="high",
                source="static_scanner",
                summary=(
                    f"受保护模块 {target_file} 仅支持旧版 SDK，禁止自动补丁虚构 API "
                    "或破坏导出契约，必须升级人工审批。"
                ),
                round_index=round_index,
            )
        )

    for match in _HTTP_CALL_PATTERN.finditer(active_body):
        if "timeout=" not in match.group(1):
            findings.append(
                ReviewFinding(
                    rule_id="QUAL-TIMEOUT",
                    severity="medium",
                    source="static_scanner",
                    summary="外部 HTTP 调用缺少显式 timeout 参数，高并发下可能拖垮工作线程池。",
                    round_index=round_index,
                )
            )
            break

    return findings


# endregion static-rules


# region graph-nodes
def _is_high_risk(finding: ReviewFinding) -> bool:
    """判断单条发现是否属于触发安全门禁的高危或严重级别。"""
    return finding.severity in ("high", "critical")


def _format_findings(findings: list[ReviewFinding]) -> str:
    """将审查发现列表格式化为供审查与修复节点消费的清单文本。"""
    if not findings:
        return "无静态扫描缺陷"
    return "\n".join(f"- [{f.severity}] {f.rule_id}: {f.summary}" for f in findings)


def _route_after_scan(state: PRReviewState) -> Literal["security_auditor", "llm_reviewer"]:
    """条件边路由函数：仅在命中高危/严重安全规则时进入专项安全审计节点。"""
    if state["security_flagged"]:
        return "security_auditor"
    return "llm_reviewer"


def _static_scanner_node(state: PRReviewState) -> dict[str, Any]:
    """节点 1：执行确定性静态规则扫描，刷新实时缺陷并经 Reducer 追加审计历史。"""
    round_idx = state["revision_count"]
    current_findings = scan_diff_rules(
        state["current_diff"],
        round_index=round_idx,
        target_file=state["target_file"],
    )
    security_flagged = any(_is_high_risk(f) for f in current_findings)
    rule_summary = (
        ", ".join(f"{f.rule_id}({f.severity})" for f in current_findings)
        if current_findings
        else "无告警"
    )
    return {
        "active_findings": current_findings,
        "findings": current_findings,
        "security_flagged": security_flagged,
        "audit_log": [
            f"[第 {round_idx + 1} 轮] static_scanner: 检出 "
            f"{len(current_findings)} 项（{rule_summary}）"
        ],
    }


def _security_auditor_node(state: PRReviewState) -> dict[str, Any]:
    """节点 2：对高危/严重安全规则补充整改基线约束，供审查与修复节点遵循。"""
    round_idx = state["revision_count"]
    high_risks = [f for f in state["active_findings"] if _is_high_risk(f)]
    rule_ids = [f.rule_id for f in high_risks]
    guidance = (
        f"安全基线强制约束（命中 {', '.join(rule_ids)}）："
        "严禁 SQL 拼接与裸 SQL 导出，所有外部请求必须显式声明 timeout；"
        "若受限于外部依赖无法安全替换，必须留待人工安全审批。"
    )
    audit_finding = ReviewFinding(
        rule_id="SEC-AUDIT-GATE",
        severity="high",
        source="security_auditor",
        summary=f"已触发安全门禁审查（关联规则：{', '.join(rule_ids)}），未清零前禁止自动合并。",
        round_index=round_idx,
    )
    return {
        "security_guidance": guidance,
        "findings": [audit_finding],
        "audit_log": [
            f"[第 {round_idx + 1} 轮] security_auditor: 下发安全整改约束（{', '.join(rule_ids)}）"
        ],
    }


def _approve_pr_node(state: PRReviewState) -> dict[str, Any]:
    """终态节点 A：所有静态与安全门禁清零后签发自动合并批准结论。"""
    summary = (
        f"{state['pr_id']} 审查通过（历经 {state['revision_count']} 轮自动修复）。"
        f"审查结论：{state['reviewer_rationale']}"
    )
    return {
        "verdict": "approved",
        "final_summary": summary,
        "audit_log": [f"[终态] approve_pr: {state['pr_id']} 已批准自动合并"],
    }


def _escalate_pr_node(state: PRReviewState) -> dict[str, Any]:
    """终态节点 B：触发循环熔断或高危无法自动修复时升级人工审批并留存审计单。"""
    remaining = ", ".join(f.rule_id for f in state["active_findings"]) or "人工复核项"
    prefix = (
        f"已触发循环熔断（达到自动修复上限 {state['max_revisions']} 轮）"
        if state["circuit_broken"]
        else "命中需人工安全签批的阻断风险"
    )
    summary = (
        f"{state['pr_id']} {prefix}，未解决缺陷：{remaining}。"
        f"最后审查说明：{state['reviewer_rationale']}"
    )
    return {
        "verdict": "escalated",
        "final_summary": summary,
        "audit_log": [f"[终态] escalate_pr: {state['pr_id']} 已升级人工审批（未解：{remaining}）"],
    }


# endregion graph-nodes


# region build-graph
def build_pr_review_graph(
    model: BaseChatModel | None = None,
    *,
    tier: Literal["fast", "smart"] = "fast",
    settings: Settings | None = None,
) -> Any:
    """组装并编译 Lab 04 自动化 PR 审查与分级修复状态机。

    Args:
        model: 可选外部注入对话模型（离线测试传 `ScriptedToolChatModel`）。
        tier: 未注入 `model` 时从模型工厂获取的档位，默认 `fast`。
        settings: 可选环境配置快照。

    Returns:
        已编译的 LangGraph `CompiledStateGraph`。
    """
    resolved_model = model or get_chat_model(tier=tier, settings=settings)
    # 在构图期绑定一次结构化输出，避免每轮节点重复绑定并兼容离线测试替身游标顺序消费
    reviewer_chain = resolved_model.with_structured_output(ReviewerDecision)
    fixer_chain = resolved_model.with_structured_output(FixPatch)

    def _review_command(
        goto: Literal["auto_fixer", "approve_pr", "escalate_pr"],
        *,
        rationale: str,
        log_entry: str,
        circuit_broken: bool = False,
    ) -> Command[Literal["auto_fixer", "approve_pr", "escalate_pr"]]:
        update: dict[str, Any] = {
            "reviewer_rationale": rationale,
            "audit_log": [log_entry],
        }
        if circuit_broken:
            update["circuit_broken"] = True
        return Command(update=update, goto=goto)

    def llm_reviewer(
        state: PRReviewState,
    ) -> Command[Literal["auto_fixer", "approve_pr", "escalate_pr"]]:
        """节点 3：大模型结构化审查并经 Command 原子更新状态、执行路由与循环熔断。"""
        round_idx = state["revision_count"]
        active = state["active_findings"]
        prompt = [
            SystemMessage(
                content=(
                    "你是资深代码与安全审查专家，请严格按 schema 输出 ReviewerDecision JSON。\n"
                    "规则：\n"
                    "1. 若当前静态扫描无任何缺陷且代码安全规范，返回 action='approve'；\n"
                    "2. 若存在未解决静态缺陷且未达自动修复上限，返回 action='request_fix'；\n"
                    "3. 仅当已达修复上限，或无静态缺陷但存在架构人工签批风险时返回 "
                    "action='escalate'；\n"
                    "4. rationale 请使用一句话简洁中文（不超过 45 字）。"
                )
            ),
            HumanMessage(
                content=(
                    f"PR: {state['pr_id']} - {state['pr_title']}\n"
                    f"当前修复轮次: {round_idx}/{state['max_revisions']}\n"
                    f"安全门禁说明: {state['security_guidance'] or '无'}\n"
                    f"当前未解决缺陷:\n{_format_findings(active)}\n\n"
                    f"当前 Diff:\n{state['current_diff']}"
                )
            ),
        ]
        decision: ReviewerDecision = reviewer_chain.invoke(prompt)

        # 统一熔断条件：有未解缺陷或模型要求继续修复，但已触达修复轮次上限
        needs_fix = bool(active) or decision.action == "request_fix"
        if needs_fix and round_idx >= state["max_revisions"]:
            return _review_command(
                "escalate_pr",
                rationale=decision.rationale,
                log_entry=(
                    f"[第 {round_idx + 1} 轮] llm_reviewer: 达到修复上限 "
                    f"{state['max_revisions']} 次，触发循环熔断 -> escalate_pr"
                ),
                circuit_broken=True,
            )

        if decision.action == "escalate" and not active:
            return _review_command(
                "escalate_pr",
                rationale=decision.rationale,
                log_entry=f"[第 {round_idx + 1} 轮] llm_reviewer: 建议升级人工复核 -> escalate_pr",
            )

        if active:
            if decision.action == "escalate":
                return _review_command(
                    "escalate_pr",
                    rationale=decision.rationale,
                    log_entry=(
                        f"[第 {round_idx + 1} 轮] llm_reviewer: 判定需人工安全签批 -> escalate_pr"
                    ),
                )
            guard_note = "（已拦截模型误放行并强制转修）" if decision.action == "approve" else ""
            return _review_command(
                "auto_fixer",
                rationale=decision.rationale,
                log_entry=(
                    f"[第 {round_idx + 1} 轮] llm_reviewer: "
                    f"判定需自动修复{guard_note} -> auto_fixer"
                ),
            )

        if decision.action == "request_fix":
            return _review_command(
                "auto_fixer",
                rationale=decision.rationale,
                log_entry=f"[第 {round_idx + 1} 轮] llm_reviewer: 发现额外可修复建议 -> auto_fixer",
            )

        return _review_command(
            "approve_pr",
            rationale=decision.rationale,
            log_entry=f"[第 {round_idx + 1} 轮] llm_reviewer: 审查通过 -> approve_pr",
        )

    def auto_fixer(state: PRReviewState) -> dict[str, Any]:
        """节点 4：根据当前缺陷与安全约束生成修复补丁并递增修复轮次，随后回环复审。"""
        next_round = state["revision_count"] + 1
        prompt = [
            SystemMessage(
                content=(
                    "你是谨慎的自动化代码修复工程师，请严格按 schema 输出 FixPatch JSON。\n"
                    "要求：\n"
                    "1. 针对 SQL 注入缺陷改为参数化查询（%s + 参数元组），"
                    "针对 HTTP 缺超时补齐 timeout=5；\n"
                    "2. 若代码中存在 `# ALLOWED-EXPORT-API: legacy_export_client` 约束，"
                    "严禁虚构或替换未安装的第三方包，必须保留原约束注释与导出入口；\n"
                    "3. patched_diff 输出完整修复后的代码或统一 Diff，"
                    "change_summary 用一句话简洁中文概括（不超过 40 字）。"
                )
            ),
            HumanMessage(
                content=(
                    f"待修复 PR: {state['pr_id']} - {state['pr_title']}\n"
                    f"安全约束: {state['security_guidance'] or '无'}\n"
                    f"待修复缺陷:\n{_format_findings(state['active_findings'])}\n\n"
                    f"原始 Diff:\n{state['current_diff']}"
                )
            ),
        ]
        patch: FixPatch = fixer_chain.invoke(prompt)
        return {
            "current_diff": patch.patched_diff,
            "revision_count": next_round,
            "security_guidance": "",
            "audit_log": [
                f"[第 {next_round} 轮修复] auto_fixer: "
                f"{patch.change_summary}（回环至 static_scanner）"
            ],
        }

    builder = StateGraph(PRReviewState)
    builder.add_node("static_scanner", _static_scanner_node)
    builder.add_node("security_auditor", _security_auditor_node)
    builder.add_node("llm_reviewer", llm_reviewer)
    builder.add_node("auto_fixer", auto_fixer)
    builder.add_node("approve_pr", _approve_pr_node)
    builder.add_node("escalate_pr", _escalate_pr_node)

    builder.add_edge(START, "static_scanner")
    builder.add_conditional_edges(
        "static_scanner",
        _route_after_scan,
        {
            "security_auditor": "security_auditor",
            "llm_reviewer": "llm_reviewer",
        },
    )
    builder.add_edge("security_auditor", "llm_reviewer")
    builder.add_edge("auto_fixer", "static_scanner")
    builder.add_edge("approve_pr", END)
    builder.add_edge("escalate_pr", END)

    return builder.compile()


# endregion build-graph


# region run-review
def run_pr_review(
    scenario: ScenarioName = "autofix",
    *,
    pr_sample: PRScenarioSample | None = None,
    max_revisions: int = 2,
    tier: Literal["fast", "smart"] = "fast",
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
) -> PRReviewReport:
    """运行 Lab 04 自动化 PR 审查与分级修复工作流并返回结构化审计报告。

    Args:
        scenario: 内置场景名（`clean` / `autofix` / `circuit-break`）。
        pr_sample: 可选自定义 PR 样本，传入后覆盖内置场景。
        max_revisions: 自动修复最大允许轮次（达到上限且缺陷未清零立即触发熔断）。
        tier: 未注入 `model` 时使用的模型工厂档位。
        model: 可选外部模型或离线测试替身。
        settings: 可选环境配置快照。

    Returns:
        包含终态裁决、熔断标记、累计历史发现与完整审计轨迹的 `PRReviewReport`。
    """
    if max_revisions < 0:
        raise ValueError("max_revisions 不能为负数。")

    sample = pr_sample or get_pr_scenario(scenario)
    graph = build_pr_review_graph(model=model, tier=tier, settings=settings)

    initial_state: PRReviewState = {
        "pr_id": sample.pr_id,
        "pr_title": sample.pr_title,
        "author": sample.author,
        "target_file": sample.target_file,
        "current_diff": sample.diff,
        "revision_count": 0,
        "max_revisions": max_revisions,
        "security_flagged": False,
        "active_findings": [],
        "findings": [],
        "audit_log": [],
        "security_guidance": "",
        "reviewer_rationale": "",
        "circuit_broken": False,
        "verdict": "pending",
        "final_summary": "",
    }

    # 为 LangGraph 运行时预留充足步数，确保由业务级 max_revisions 熔断而非底层超步崩溃
    recursion_limit = max(25, (max_revisions + 2) * 5)
    final_state: PRReviewState = graph.invoke(
        initial_state,
        config={"recursion_limit": recursion_limit},
    )

    verdict: Literal["approved", "escalated"] = (
        "approved" if final_state["verdict"] == "approved" else "escalated"
    )
    return PRReviewReport(
        scenario=sample.scenario,
        pr_id=final_state["pr_id"],
        pr_title=final_state["pr_title"],
        author=final_state["author"],
        verdict=verdict,
        circuit_broken=final_state["circuit_broken"],
        revision_count=final_state["revision_count"],
        max_revisions=final_state["max_revisions"],
        total_findings=final_state["findings"],
        remaining_findings=final_state["active_findings"],
        audit_log=final_state["audit_log"],
        final_diff=final_state["current_diff"],
        final_summary=final_state["final_summary"],
    )


# endregion run-review
