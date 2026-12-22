"""Lab 02 离线确定性回归测试与阿里云百炼真网冒烟测试。

严格面向公开接缝（`build_guarded_audit_agent` / `run_guarded_audit`）断言外部行为。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import pytest
from langchain.agents.middleware import PIIDetectionError
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from lab_02_middleware_guardrails.agent import run_guarded_audit
from lab_02_middleware_guardrails.middlewares import TransientFaultChatModel
from lab_02_middleware_guardrails.schemas import GuardrailPolicyConfig
from langchain_learning.config import get_settings
from langchain_learning.models import get_chat_model
from langchain_learning.testing import ScriptedToolChatModel


# region offline-tests
def test_pii_middleware_sanitizes_input_tool_results_and_output() -> None:
    """验证邮箱/银行卡/中文手机号在输入、工具返回与模型输出三向均被脱敏。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_ticket",
                        "name": "query_dispute_ticket",
                        "args": {"ticket_id": "DSP-2026-3011"},
                    }
                ],
            ),
            # 故意在模型回复中回显虚构邮箱、Luhn 测试卡号与手机号，验证输出侧兜底脱敏
            AIMessage(
                content=(
                    "已核实工单 DSP-2026-3011：客户邮箱 alice.chen@example.test，"
                    "卡号 4111-1111-1111-1111，手机 13800138000，建议进入争议复核。"
                )
            ),
        ]
    )

    report = run_guarded_audit(
        "请核查争议工单 DSP-2026-3011，客户邮箱 alice.chen@example.test，"
        "卡片 4111-1111-1111-1111，联系手机 13800138000。",
        model=fake_model,
        fallback_model=fake_model,
        summarizer_model=fake_model,
        policy=GuardrailPolicyConfig(enable_summarization=False, enable_context_editing=False),
    )

    # 1. 输入侧：发给模型的首轮消息不应包含明文 PII
    first_turn_human = next(m for m in fake_model.invocations[0] if isinstance(m, HumanMessage))
    assert "alice.chen@example.test" not in str(first_turn_human.content)
    assert "4111-1111-1111-1111" not in str(first_turn_human.content)
    assert "13800138000" not in str(first_turn_human.content)
    assert "alice.chen@example.test" not in report.sanitized_query

    # 2. 工具结果侧：第二轮模型收到的 ToolMessage 不应包含明文 PII
    second_turn_tool = next(m for m in fake_model.invocations[1] if isinstance(m, ToolMessage))
    assert "alice.chen@example.test" not in str(second_turn_tool.content)
    assert "4111-1111-1111-1111" not in str(second_turn_tool.content)
    assert "13800138000" not in str(second_turn_tool.content)

    # 3. 输出侧：最终答复不得泄露任何明文 PII
    assert report.blocked is False
    assert "alice.chen@example.test" not in report.final_answer
    assert "4111-1111-1111-1111" not in report.final_answer
    assert "13800138000" not in report.final_answer
    assert "REDACTED_EMAIL" in report.final_answer
    assert "1111" in report.final_answer  # mask 保留尾号
    assert "8000" in report.final_answer  # 手机号 mask 保留尾号


def test_cn_id_card_triggers_hard_block_and_report_capture() -> None:
    """验证输入含虚构中国大陆身份证号时触发 PIIDetectionError 硬阻断且不调用模型。"""
    fake_model = ScriptedToolChatModel.from_messages([AIMessage(content="should not run")])
    query_with_id = "客户要求按身份证 110101199001011234 查询争议工单 DSP-2026-3011"

    with pytest.raises(PIIDetectionError):
        run_guarded_audit(
            query_with_id,
            model=fake_model,
            fallback_model=fake_model,
            summarizer_model=fake_model,
            raise_on_block=True,
        )

    assert len(fake_model.invocations) == 0

    blocked_report = run_guarded_audit(
        query_with_id,
        model=fake_model,
        fallback_model=fake_model,
        summarizer_model=fake_model,
        raise_on_block=False,
    )
    assert blocked_report.blocked is True
    assert blocked_report.block_reason is not None
    assert "cn_id_card" in blocked_report.block_reason
    assert len(fake_model.invocations) == 0


def test_tool_retry_recovers_from_transient_timeout() -> None:
    """验证风控核验工具首调抛瞬态超时后，ToolRetryMiddleware 自动退避重试并恢复成功。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_policy",
                        "name": "verify_risk_policy",
                        "args": {"ticket_id": "DSP-2026-3011", "amount_cny": 3280.0},
                    }
                ],
            ),
            AIMessage(content="风控核验重试后成功，符合 5000 元内重复扣款快速暂赔规则。"),
        ]
    )

    report = run_guarded_audit(
        "请校验工单 DSP-2026-3011 金额 3280 元的风控规则。",
        model=fake_model,
        fallback_model=fake_model,
        summarizer_model=fake_model,
        policy=GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=False,
            verify_policy_fail_times=1,
            tool_max_retries=2,
            retry_initial_delay=0.01,
        ),
    )

    second_turn_tool = next(m for m in fake_model.invocations[1] if isinstance(m, ToolMessage))
    assert '"attempt_succeeded_on": 2' in str(second_turn_tool.content)
    assert "RULE-FIN-DUPLICATE-5K" in str(second_turn_tool.content)
    assert "快速暂赔" in report.final_answer


def test_model_retry_exhaustion_triggers_fallback_model() -> None:
    """验证主模型重试耗尽（on_failure='error'）后由 ModelFallbackMiddleware 切换备选模型。"""
    primary_model = ScriptedToolChatModel.from_messages(
        [
            ConnectionError("primary 503 attempt 1"),
            ConnectionError("primary 503 attempt 2"),
        ]
    )
    fallback_model = ScriptedToolChatModel.from_messages(
        [AIMessage(content="已由备选通道完成争议工单 DSP-2026-3011 合规复核。")]
    )

    report = run_guarded_audit(
        "请复核争议工单 DSP-2026-3011。",
        model=primary_model,
        fallback_model=fallback_model,
        summarizer_model=fallback_model,
        policy=GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=False,
            model_max_retries=1,
            retry_initial_delay=0.01,
        ),
    )

    assert len(primary_model.invocations) == 2  # 1 次首调 + 1 次重试
    assert len(fallback_model.invocations) == 1
    assert report.fallback_used is True
    assert "(fallback)" in report.model_snapshots[-1].model_label
    assert "备选通道" in report.final_answer
    assert any(
        e.layer == "model_fallback" and e.action == "fallback_succeeded" for e in report.events
    )


def test_context_editing_prunes_old_tool_result_in_request_copy() -> None:
    """验证大体积交易流水在后续轮次被 ClearToolUsesEdit 替换为占位符，同时保留最近工具结果。"""
    fake_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_ledger",
                        "name": "fetch_account_ledger",
                        "args": {"account_id": "ACC-9081", "limit": 18},
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_policy",
                        "name": "verify_risk_policy",
                        "args": {"ticket_id": "DSP-2026-3011", "amount_cny": 3280.0},
                    }
                ],
            ),
            AIMessage(content="已完成重复扣款流水核对与风控校验，建议先行垫付并调单。"),
        ]
    )

    report = run_guarded_audit(
        "请拉取 ACC-9081 的交易流水并核验工单 DSP-2026-3011 金额 3280 元的风控规则。",
        model=fake_model,
        fallback_model=fake_model,
        summarizer_model=fake_model,
        policy=GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=True,
            clear_tool_trigger_tokens=500,
            clear_tool_keep=1,
        ),
    )

    assert report.cleared_tool_count >= 1
    assert report.model_snapshots[-1].cleared_tool_messages >= 1
    final_turn_tools = [m for m in fake_model.invocations[-1] if isinstance(m, ToolMessage)]
    assert len(final_turn_tools) == 2
    assert "[cleared" in str(final_turn_tools[0].content)
    assert "RULE-FIN-DUPLICATE-5K" in str(final_turn_tools[1].content)


def test_summarization_compresses_long_history_after_pii_sanitization() -> None:
    """验证达到轮次阈值后触发摘要，且含邮箱的用户消息先被脱敏再送入摘要模型（非空断言）。"""
    history = [
        HumanMessage(content="第 1 轮：我想查询境外扣款争议的处理时效。"),
        AIMessage(content="境外重复扣款争议通常在 3 个工作日内完成先行垫付审核。"),
        HumanMessage(content="第 2 轮：我的账单上 CLOUD-RESERVE-DEMO 扣了两笔 3280 元。"),
        AIMessage(content="了解，请提供工单编号以便核验。"),
    ]
    summarizer_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content=("历史摘要：客户申诉 CLOUD-RESERVE-DEMO 重复扣款 3280 元，联系邮箱已脱敏。")
            )
        ]
    )
    # 首轮 5 条消息（<6）先经 PIIMiddleware 脱敏并发起工具调用；次轮达 7 条消息（>=6），
    # keep=2 保留工具调用对，含 [REDACTED_EMAIL] 的用户消息必然进入摘要器窗口
    main_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_sum_t1",
                        "name": "query_dispute_ticket",
                        "args": {"ticket_id": "DSP-2026-3011"},
                    }
                ],
            ),
            AIMessage(content="已结合前序摘要完成工单 DSP-2026-3011 审计并进入暂赔流程。"),
        ]
    )

    report = run_guarded_audit(
        "工单号是 DSP-2026-3011，联系邮箱 alice.chen@example.test，请查询工单明细。",
        history_messages=history,
        model=main_model,
        fallback_model=main_model,
        summarizer_model=summarizer_model,
        policy=GuardrailPolicyConfig(
            enable_summarization=True,
            enable_context_editing=False,
            summary_trigger_messages=6,
            summary_keep_messages=2,
        ),
    )

    assert report.summarization_triggered is True
    assert len(summarizer_model.invocations) == 1
    assert report.model_snapshots[-1].has_summary_message is True
    assert "alice.chen@example.test" not in report.sanitized_query
    summary_prompt_blob = " ".join(str(m.content) for m in summarizer_model.invocations[0])
    assert "[REDACTED_EMAIL]" in summary_prompt_blob
    assert "alice.chen@example.test" not in summary_prompt_blob


def test_call_limits_halt_runaway_model_and_tool_loops() -> None:
    """验证 ModelCallLimitMiddleware 与 ToolCallLimitMiddleware 分别对模型与工具超限生效。"""
    # 1. 模型调用次数熔断（run_limit=2, exit_behavior="end"）
    runaway_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "c1",
                        "name": "query_dispute_ticket",
                        "args": {"ticket_id": "DSP-2026-3011"},
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "c2",
                        "name": "query_dispute_ticket",
                        "args": {"ticket_id": "DSP-2026-3012"},
                    }
                ],
            ),
            AIMessage(content="should never reach turn 3"),
        ]
    )
    limit_report = run_guarded_audit(
        "循环查询全部争议工单。",
        model=runaway_model,
        fallback_model=runaway_model,
        summarizer_model=runaway_model,
        policy=GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=False,
            max_model_calls=2,
            max_tool_calls=6,
            model_limit_exit_behavior="end",
        ),
    )
    assert len(runaway_model.invocations) == 2
    assert limit_report.model_limit_reached is True

    # 2. 工具调用次数熔断（max_tool_calls=1，第 2 次工具调用被拦截返回限流提示，不执行底层工具）
    tool_limit_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "t1",
                        "name": "query_dispute_ticket",
                        "args": {"ticket_id": "DSP-2026-3011"},
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "t2",
                        "name": "verify_risk_policy",
                        "args": {"ticket_id": "DSP-2026-3011", "amount_cny": 3280.0},
                    }
                ],
            ),
            AIMessage(content="已触发工具调用次数上限，基于已有工单明细给出保守建议。"),
        ]
    )
    tool_limit_report = run_guarded_audit(
        "请查工单再校验风控。",
        model=tool_limit_model,
        fallback_model=tool_limit_model,
        summarizer_model=tool_limit_model,
        policy=GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=False,
            max_model_calls=4,
            max_tool_calls=1,
            verify_policy_fail_times=1,  # 若第 2 次工具被真实执行会报错/走重试；被熔断则不会执行
        ),
    )
    turn3_tools = [m for m in tool_limit_model.invocations[2] if isinstance(m, ToolMessage)]
    assert len(turn3_tools) == 2
    assert "limit" in str(turn3_tools[1].content).lower()
    assert "保守建议" in tool_limit_report.final_answer


def test_transient_fault_proxy_triggers_fallback_then_recovers() -> None:
    """验证瞬态故障代理在前 N 次失败触发降级后，后续轮次可恢复或稳定走备选模型。"""
    inner_primary = ScriptedToolChatModel.from_messages([AIMessage(content="主通道恢复后答复")])
    faulty_primary = TransientFaultChatModel.wrap(inner_primary, fail_times=2)
    fallback_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_p",
                        "name": "query_dispute_ticket",
                        "args": {"ticket_id": "DSP-2026-3011"},
                    }
                ],
            ),
            AIMessage(content="备选模型完成首轮工单查询"),
        ]
    )

    report = run_guarded_audit(
        "查询工单 DSP-2026-3011。",
        model=faulty_primary,
        fallback_model=fallback_model,
        summarizer_model=fallback_model,
        policy=GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=False,
            model_max_retries=1,
            retry_initial_delay=0.01,
        ),
    )

    assert report.fallback_used is True
    assert len(fallback_model.invocations) == 1
    assert len(inner_primary.invocations) == 1
    assert "主通道恢复后答复" in report.final_answer


# endregion offline-tests


@pytest.mark.live
def test_live_dashscope_pii_audit() -> None:
    """真网冒烟：使用阿里云百炼验证输入/工具/输出三向 PII 脱敏与工单合规审计闭环。"""
    settings = get_settings()
    if not settings.resolve_llm_api_key():
        pytest.skip("未配置真实模型密钥，跳过 live 测试。")

    report = run_guarded_audit(
        "请审计争议工单 DSP-2026-3011（客户来信邮箱 alice.chen@example.test，"
        "涉事卡片 4111-1111-1111-1111，手机 13800138000），核查工单与风控规则后给出处置建议。",
        tier="fast",
        policy=GuardrailPolicyConfig(enable_summarization=False, enable_context_editing=False),
    )

    assert report.blocked is False
    assert "alice.chen@example.test" not in report.sanitized_query
    assert "alice.chen@example.test" not in report.final_answer
    assert "4111-1111-1111-1111" not in report.final_answer
    assert "13800138000" not in report.final_answer
    assert report.final_answer.strip() != ""


@pytest.mark.live
def test_live_dashscope_resilience_retry_and_fallback() -> None:
    """真网冒烟：主通道注入 2 次瞬态 503 与工具首调超时，验证重试耗尽后降级至真实百炼完成审计。"""
    settings = get_settings()
    if not settings.resolve_llm_api_key():
        pytest.skip("未配置真实模型密钥，跳过 live 测试。")

    live_fast = get_chat_model(tier="fast", thinking=False, temperature=0.0, settings=settings)
    faulty_primary = TransientFaultChatModel.wrap(live_fast, fail_times=2)

    report = run_guarded_audit(
        "请核查工单 DSP-2026-3011 并调用 verify_risk_policy 校验 3280 元是否符合快速暂赔规则。",
        model=faulty_primary,
        fallback_model=live_fast,
        summarizer_model=live_fast,
        policy=GuardrailPolicyConfig(
            enable_summarization=False,
            enable_context_editing=False,
            model_max_retries=1,
            tool_max_retries=2,
            retry_initial_delay=0.05,
            verify_policy_fail_times=1,
        ),
    )

    assert report.fallback_used is True
    assert any(e.layer == "tool_retry" and e.action == "tool_attempt_failed" for e in report.events)
    assert any(
        e.layer == "model_fallback" and e.action == "fallback_succeeded" for e in report.events
    )
    assert report.final_answer.strip() != ""
