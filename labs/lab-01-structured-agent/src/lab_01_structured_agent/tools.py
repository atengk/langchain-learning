"""Lab 01 强契约工具集（含输入边界校验与可恢复错误提示）。

生产级工具的核心原则：校验失败或查无记录时不要直接抛出未捕获异常中断整个 Agent，
而应返回结构化 JSON 错误码与纠错线索，让模型自主完成参数修正或安全降级。

@author Ateng
@since 2026-12-18
"""

from __future__ import annotations

import json
import re

from langchain_core.tools import tool
from pydantic import BaseModel, Field

_TICKET_ID_PATTERN = re.compile(r"^INC-\d{4}-\d{4}$")

_TICKETS_DB: dict[str, dict[str, object]] = {
    "INC-2026-0842": {
        "ticket_id": "INC-2026-0842",
        "service": "payment-gateway",
        "title": "支付网关 P99 延迟突破 4.8s，伴随数据库连接池耗尽告警",
        "error_rate_pct": 14.6,
        "p99_ms": 4820,
        "reported_at": "2026-12-18T08:15:00+08:00",
        "symptoms": "HikariPool-1 - Connection is not available, request timed out after 3000ms",
    },
    "INC-2026-0843": {
        "ticket_id": "INC-2026-0843",
        "service": "order-service",
        "title": "订单导出报表偶发 504 超时",
        "error_rate_pct": 1.2,
        "p99_ms": 1850,
        "reported_at": "2026-12-18T08:40:00+08:00",
        "symptoms": "Slow query on order_archive_2025 without partition filter",
    },
}

_RELEASES_DB: dict[str, list[dict[str, str]]] = {
    "payment-gateway": [
        {
            "version": "v2.4.1",
            "deployed_at": "2026-12-18T08:02:00+08:00",
            "change": "将支付回调异步化并把 DB 连接池上限从 50 误调低至 10",
            "rollback_target": "v2.4.0",
        }
    ],
    "order-service": [
        {
            "version": "v3.1.0",
            "deployed_at": "2026-12-16T22:30:00+08:00",
            "change": "新增年度大表导出接口",
            "rollback_target": "v3.0.9",
        }
    ],
}

_OWNERS_DB: dict[str, dict[str, str]] = {
    "payment-gateway": {
        "team": "核心交易与支付平台组",
        "oncall": "张工（支付值班主责）",
        "sla": "P1 需 15 分钟内响应，写操作变更必须经值班负责人审批",
    },
    "order-service": {
        "team": "订单履约研发组",
        "oncall": "李工（订单值班）",
        "sla": "P2 需 30 分钟内响应",
    },
}


# region tools-contract
class TicketLookupInput(BaseModel):
    """工单查询入参契约。"""

    ticket_id: str = Field(
        description="标准工单编号，格式必须为 INC-YYYY-NNNN（例如 INC-2026-0842）"
    )


class ServiceQueryInput(BaseModel):
    """按微服务名查询发布或负责人的入参契约。"""

    service_name: str = Field(description="微服务名称（如 payment-gateway、order-service）")


@tool("lookup_ticket", args_schema=TicketLookupInput)
def lookup_ticket(ticket_id: str) -> str:
    """按工单编号查询线上故障工单明细。若编号格式错误或不存在，返回可恢复纠错线索。"""
    normalized = ticket_id.strip().upper()
    if not _TICKET_ID_PATTERN.match(normalized):
        return json.dumps(
            {
                "ok": False,
                "error_code": "INVALID_TICKET_FORMAT",
                "message": f"工单编号 `{ticket_id}` 不符合标准格式 INC-YYYY-NNNN。",
                "hint": "请检查用户输入中的数字片段，或从下列活跃工单中匹配正确编号重试。",
                "active_tickets": sorted(_TICKETS_DB.keys()),
            },
            ensure_ascii=False,
        )

    record = _TICKETS_DB.get(normalized)
    if record is None:
        return json.dumps(
            {
                "ok": False,
                "error_code": "TICKET_NOT_FOUND",
                "message": f"未查询到工单 `{normalized}`。",
                "active_tickets": sorted(_TICKETS_DB.keys()),
            },
            ensure_ascii=False,
        )

    return json.dumps({"ok": True, "ticket": record}, ensure_ascii=False)


@tool("check_recent_release", args_schema=ServiceQueryInput)
def check_recent_release(service_name: str) -> str:
    """查询指定微服务最近一次生产发布变更及回滚目标版本。"""
    key = service_name.strip().lower()
    releases = _RELEASES_DB.get(key)
    if not releases:
        return json.dumps(
            {
                "ok": False,
                "error_code": "SERVICE_NOT_FOUND",
                "message": f"未找到服务 `{service_name}` 的近期发布记录。",
                "known_services": sorted(_RELEASES_DB.keys()),
            },
            ensure_ascii=False,
        )
    return json.dumps({"ok": True, "service": key, "releases": releases}, ensure_ascii=False)


@tool("get_service_owner", args_schema=ServiceQueryInput)
def get_service_owner(service_name: str) -> str:
    """查询指定微服务的责任团队、值班工程师与 SLA 审批规范。"""
    key = service_name.strip().lower()
    owner = _OWNERS_DB.get(key)
    if owner is None:
        return json.dumps(
            {
                "ok": False,
                "error_code": "OWNER_NOT_FOUND",
                "message": f"未维护服务 `{service_name}` 的值班路由信息。",
                "known_services": sorted(_OWNERS_DB.keys()),
            },
            ensure_ascii=False,
        )
    return json.dumps({"ok": True, "service": key, "owner": owner}, ensure_ascii=False)


# endregion tools-contract

TRIAGE_TOOLS = [lookup_ticket, check_recent_release, get_service_owner]
