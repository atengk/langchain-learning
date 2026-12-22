"""Lab 02 金融/客服敏感工单审计工具集（100% 本地虚构仿真样本）。

包含 3 个职责正交的业务工具：
- `query_dispute_ticket`：返回含虚构邮箱、Luhn 仿真卡号与手机号的争议工单，用于验证工具侧 PII 脱敏；
- `fetch_account_ledger`：返回高体量交易流水明细，用于触发 `ClearToolUsesEdit` 工具结果裁剪；
- `verify_risk_policy`：支持可控瞬态超时故障注入，用于验证 `ToolRetryMiddleware` 自动退避重试。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

_DISPUTE_TICKETS: dict[str, dict[str, Any]] = {
    "DSP-2026-3011": {
        "ticket_id": "DSP-2026-3011",
        "account_id": "ACC-9081",
        "customer_name": "陈女士（测试档案）",
        "customer_email": "alice.chen@example.test",
        "card_number": "4111-1111-1111-1111",
        "phone": "13800138000",
        "dispute_type": "境外重复扣款争议",
        "amount_cny": 3280.0,
        "merchant": "CLOUD-RESERVE-DEMO",
        "created_at": "2026-12-21T19:12:00+08:00",
        "summary": "同一商户在 2 分钟内连续扣款两笔 3280 元，持卡人申诉第 2 笔为重复扣款。",
    },
    "DSP-2026-3012": {
        "ticket_id": "DSP-2026-3012",
        "account_id": "ACC-9082",
        "customer_name": "王先生（测试档案）",
        "customer_email": "bob.wang@example.test",
        "card_number": "4111-1111-1111-1111",
        "phone": "13900139000",
        "dispute_type": "未授权小额免密消费",
        "amount_cny": 680.0,
        "merchant": "TRANSIT-DEMO-HUB",
        "created_at": "2026-12-21T20:05:00+08:00",
        "summary": "夜间地铁闸机联机重试产生一笔异常扣款，需核对交易流水并触发风控规则核验。",
    },
}


class DisputeTicketInput(BaseModel):
    """查询客服争议工单明细的入参契约。"""

    ticket_id: str = Field(description="争议工单编号，例如 DSP-2026-3011")


class AccountLedgerInput(BaseModel):
    """拉取账户历史交易流水的入参契约。"""

    account_id: str = Field(description="客户账户编号，例如 ACC-9081")
    limit: int = Field(default=18, ge=1, le=30, description="返回的近期交易流水条数")


class RiskPolicyInput(BaseModel):
    """校验争议赔付与风控规则的入参契约。"""

    ticket_id: str = Field(description="争议工单编号，例如 DSP-2026-3011")
    amount_cny: float = Field(gt=0, description="争议金额（人民币元）")


# region dispute-tools
def build_dispute_tools(*, verify_policy_fail_times: int = 0) -> list[BaseTool]:
    """构建带独立故障注入计数器的客服争议审计工具列表。

    每次调用返回全新闭包实例，避免并发请求或不同单元测试之间共享故障计数状态。

    Args:
        verify_policy_fail_times: `verify_risk_policy` 前几次调用抛出瞬态 `TimeoutError`，
            默认 `0` 表示正常返回；设为 `1` 或 `2` 可确定性验证 `ToolRetryMiddleware`。

    Returns:
        包含 3 个强契约 `@tool` 实例的列表。
    """
    policy_attempts = 0

    @tool("query_dispute_ticket", args_schema=DisputeTicketInput)
    def query_dispute_ticket(ticket_id: str) -> str:
        """按工单号查询金融客服争议工单详情（含联系信息与争议金额）。"""
        key = ticket_id.strip().upper()
        record = _DISPUTE_TICKETS.get(key)
        if record is None:
            return json.dumps(
                {
                    "ok": False,
                    "error_code": "DISPUTE_NOT_FOUND",
                    "message": f"未找到争议工单 `{ticket_id}`。",
                    "available_tickets": sorted(_DISPUTE_TICKETS.keys()),
                },
                ensure_ascii=False,
            )
        return json.dumps({"ok": True, "ticket": record}, ensure_ascii=False)

    @tool("fetch_account_ledger", args_schema=AccountLedgerInput)
    def fetch_account_ledger(account_id: str, limit: int = 18) -> str:
        """拉取账户近期详细交易流水 JSON（高体量报文，用于核对重复扣款与上下文裁剪演练）。"""
        normalized = account_id.strip().upper()
        entries: list[dict[str, Any]] = []
        for idx in range(1, limit + 1):
            is_duplicate = idx in (1, 2)
            entries.append(
                {
                    "seq": idx,
                    "tx_id": f"TX-20261221-{idx:04d}",
                    "account_id": normalized,
                    "merchant": "CLOUD-RESERVE-DEMO" if is_duplicate else f"MERCHANT-STD-{idx:02d}",
                    "channel": "CROSS_BORDER_POS" if is_duplicate else "DOMESTIC_ONLINE",
                    "amount_cny": 3280.0 if is_duplicate else round(45.5 + idx * 12.3, 2),
                    "status": "DUPLICATE_SUSPECT" if idx == 2 else "SETTLED",
                    "auth_code": f"AUTH{8000 + idx}",
                    "risk_note": (
                        "与前序交易间隔 94 秒、商户号与金额完全一致，命中重复扣款风控特征。"
                        if idx == 2
                        else "常规消费已清分，设备指纹与常用地理位置匹配，无异常风控告警记录。"
                    ),
                }
            )
        return json.dumps(
            {
                "ok": True,
                "account_id": normalized,
                "returned_count": len(entries),
                "duplicate_pair": ["TX-20261221-0001", "TX-20261221-0002"],
                "entries": entries,
            },
            ensure_ascii=False,
        )

    @tool("verify_risk_policy", args_schema=RiskPolicyInput)
    def verify_risk_policy(ticket_id: str, amount_cny: float) -> str:
        """调用风控策略引擎核验争议金额是否符合快速暂赔规则（支持瞬态超时仿真）。"""
        nonlocal policy_attempts
        policy_attempts += 1
        if policy_attempts <= verify_policy_fail_times:
            raise TimeoutError(
                f"风控策略网关瞬态超时（第 {policy_attempts} 次尝试，504 Gateway Timeout）"
            )

        eligible_fast_refund = amount_cny <= 5000.0
        return json.dumps(
            {
                "ok": True,
                "ticket_id": ticket_id.strip().upper(),
                "amount_cny": amount_cny,
                "attempt_succeeded_on": policy_attempts,
                "fast_provisional_credit": eligible_fast_refund,
                "policy_rule": (
                    "RULE-FIN-DUPLICATE-5K" if eligible_fast_refund else "RULE-MANUAL-L2"
                ),
                "recommendation": (
                    "符合 5000 元内重复扣款先行垫付条件，请向发卡清算组发起拒付调单并通知客户。"
                    if eligible_fast_refund
                    else "金额超过自动垫付阈值，需升级风控二级人工复核。"
                ),
            },
            ensure_ascii=False,
        )

    return [query_dispute_ticket, fetch_account_ledger, verify_risk_policy]


# endregion dispute-tools
