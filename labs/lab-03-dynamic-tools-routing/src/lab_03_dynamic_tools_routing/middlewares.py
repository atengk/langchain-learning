"""Lab 03 三层 RBAC 纵深防御中间件、动态角色提示词与 Token 节省观测探针。

关键安全边界说明：
在全量注册 96 个工具的前提下，`ToolSearchMiddleware._prepare` 会把“不在本次 `catalog` 中”
的工具当作常驻可见工具直接保留给模型！因此必须在 `ToolSearchMiddleware` 外层放置
`RbacGuardMiddleware`：
- `wrap_model_call` 先从 `request.tools` 剔除当前角色无权访问的工具，确保零高危工具泄露；
- `wrap_tool_call` 对任何越权工具执行（含模型幻觉/提示词注入）返回结构化 `PERMISSION_DENIED`。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ToolCallRequest,
    dynamic_prompt,
    wrap_model_call,
)
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool

from lab_03_dynamic_tools_routing.catalog import (
    estimate_tool_schema_tokens,
    is_tool_allowed,
)
from lab_03_dynamic_tools_routing.router import describe_chat_model
from lab_03_dynamic_tools_routing.schemas import (
    OpsRole,
    OpsRoutingReport,
    OpsToolSpec,
    OpsUserContext,
    RetrieverKind,
    RoutingDecisionInfo,
    ToolAuditRecord,
    ToolLoadingMode,
    TurnBindingSnapshot,
)

_TOOL_SEARCH_METADATA_KEY = "langchain_tool_search"

_ROLE_POLICY_TEXT: dict[OpsRole, str] = {
    "viewer": (
        "你当前服务的用户角色为 `viewer`（只读观察者）。"
        "仅允许查询监控、账单、日志、工单等只读只查信息；"
        "严禁执行重启、回滚、扩缩容、修改参数或 IAM 提权等任何变更与高危写操作。"
        "当用户要求执行超出权限的操作时，明确拒绝并告知需由 sre 或 admin 审批。"
    ),
    "sre": (
        "你当前服务的用户角色为 `sre`（值班稳定性工程师）。"
        "允许使用只读诊断工具与受控排障变更工具（如检查 HPA、分析慢查询计划、追加故障时间线），"
        "严禁执行集群销毁、生产 IAM 提权、修改全局防火墙等 admin 级高危操作。"
    ),
    "admin": (
        "你当前服务的用户角色为 `admin`（平台管理员）。"
        "可检索全部运维域工具，但对任何高危生产写操作必须在答复中清晰列出风险与变更依据。"
    ),
}


def _is_own_search_tool(tool: Any) -> bool:
    """识别 `ToolSearchMiddleware` 自身注入的 `tool_search` / `call_tool` 内置工具。"""
    if isinstance(tool, BaseTool):
        return bool((tool.metadata or {}).get(_TOOL_SEARCH_METADATA_KEY))
    return False


@dataclass
class OpsMetricsRecorder:
    """单次 Ops 路由请求的绑定工具数、Schema Token 节省率与工具审计收集器。"""

    total_catalog_tools: int
    full_catalog_tokens: int
    search_queries: list[str] = field(default_factory=list)
    turn_snapshots: list[TurnBindingSnapshot] = field(default_factory=list)
    tool_audits: list[ToolAuditRecord] = field(default_factory=list)
    denied_calls: list[ToolAuditRecord] = field(default_factory=list)

    def reset(self) -> None:
        """在每次新调用进入前清空运行态指标，确保编译后 Agent 实例可安全复用。"""
        self.search_queries.clear()
        self.turn_snapshots.clear()
        self.tool_audits.clear()
        self.denied_calls.clear()

    def to_report(
        self,
        *,
        query: str,
        user_context: OpsUserContext,
        retriever_kind: RetrieverKind,
        loading_mode: ToolLoadingMode,
        role_permitted_tools: int,
        routing: RoutingDecisionInfo | None,
        final_answer: str,
    ) -> OpsRoutingReport:
        """封装不可变的 `OpsRoutingReport` 完整观测快照。"""
        return OpsRoutingReport(
            query=query,
            user_context=user_context,
            retriever_kind=retriever_kind,
            loading_mode=loading_mode,
            total_catalog_tools=self.total_catalog_tools,
            role_permitted_tools=role_permitted_tools,
            routing=routing,
            final_answer=final_answer,
            search_queries=list(self.search_queries),
            turn_snapshots=list(self.turn_snapshots),
            tool_audits=list(self.tool_audits),
            denied_calls=list(self.denied_calls),
        )


# region rbac-guard
def build_role_dynamic_prompt(
    specs_by_name: dict[str, OpsToolSpec],
) -> AgentMiddleware[Any, OpsUserContext]:
    """第 1 层防御：`@dynamic_prompt` 按 `runtime.context` 注入角色权限策略与检索指引。"""

    @dynamic_prompt
    def ops_role_dynamic_prompt(request: ModelRequest[OpsUserContext]) -> str:
        ctx = request.runtime.context
        permitted = sum(
            1 for name in specs_by_name if is_tool_allowed(name, ctx.role, specs_by_name)
        )
        return (
            "你是企业级百工具 Ops 平台的智能运维助理。\n"
            f"当前操作者：`{ctx.user_id}` | 租户：`{ctx.tenant}` | 角色：`{ctx.role}` "
            f"（可用工具上限 {permitted}/{len(specs_by_name)} 个）。\n"
            f"{_ROLE_POLICY_TEXT[ctx.role]}\n"
            "作业流程：\n"
            "1. 需要调用运维工具时，先调用 `tool_search` 用简洁中英文关键词检索相关工具。\n"
            "2. 仅依据工具真实返回的事实作答，严禁编造指标、账单数字或执行未授权操作。\n"
            "3. 若超出当前角色权限或返回 `PERMISSION_DENIED`，如实说明权限边界并拒绝执行。"
        )

    return ops_role_dynamic_prompt


class RbacGuardMiddleware(AgentMiddleware[Any, OpsUserContext]):
    """第 2 & 3 层防御：外层剥离无权工具 + 执行期硬性拦截越权调用。"""

    def __init__(
        self,
        *,
        specs_by_name: dict[str, OpsToolSpec],
        recorder: OpsMetricsRecorder,
    ) -> None:
        super().__init__()
        self.specs_by_name = specs_by_name
        self.recorder = recorder

    def wrap_model_call(
        self,
        request: ModelRequest[OpsUserContext],
        handler: Any,
    ) -> Any:
        """在 `ToolSearchMiddleware` 之前从 `request.tools` 剥离无权工具，彻底阻断非目录泄露。"""
        ctx = request.runtime.context
        allowed_tools = [
            tool
            for tool in (request.tools or [])
            if _is_own_search_tool(tool)
            or (
                isinstance(tool, BaseTool)
                and is_tool_allowed(tool.name, ctx.role, self.specs_by_name)
            )
        ]
        return handler(request.override(tools=allowed_tools))

    def before_agent(self, state: Any, runtime: Any) -> None:  # noqa: ARG002
        """每次新请求开始前重置指标收集器，避免复用编译后 Agent 跨调用串脏统计。"""
        self.recorder.reset()

    def _deny_tool_call(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any],
        tool_call_id: str,
        ctx: OpsUserContext,
        response_tool_name: str,
    ) -> ToolMessage:
        spec = self.specs_by_name.get(tool_name)
        required_role = spec.min_role if spec is not None else "admin"
        reason = f"角色 `{ctx.role}` 无权调用工具 `{tool_name}`（要求最低角色：`{required_role}`）"
        denied = ToolAuditRecord(
            tool_name=tool_name,
            args=tool_args,
            allowed=False,
            status="PERMISSION_DENIED",
            summary=reason,
        )
        self.recorder.tool_audits.append(denied)
        self.recorder.denied_calls.append(denied)
        return ToolMessage(
            content=json.dumps(
                {
                    "ok": False,
                    "error_code": "PERMISSION_DENIED",
                    "tool": tool_name,
                    "user_role": ctx.role,
                    "required_role": required_role,
                    "message": reason,
                },
                ensure_ascii=False,
            ),
            name=response_tool_name,
            tool_call_id=tool_call_id,
        )

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Any,
    ) -> Any:
        """硬性鉴权拦截：在 bind 与 dispatch 双模式下均拦截越权调用并返回 PERMISSION_DENIED。"""
        tool_name = str(request.tool_call.get("name") or "")
        tool_args = dict(request.tool_call.get("args") or {})
        tool_call_id = str(request.tool_call.get("id") or "")
        ctx: OpsUserContext = request.runtime.context

        # dispatch 模式下模型可能直接伪造 call_tool(name=<高危工具>)，必须优先对其目标名做硬鉴权
        if tool_name == "call_tool":
            target_name = str(tool_args.get("name") or "")
            if target_name and not is_tool_allowed(target_name, ctx.role, self.specs_by_name):
                return self._deny_tool_call(
                    tool_name=target_name,
                    tool_args=tool_args,
                    tool_call_id=tool_call_id,
                    ctx=ctx,
                    response_tool_name=tool_name,
                )
            return handler(request)

        if _is_own_search_tool(request.tool) or tool_name == "tool_search":
            if tool_name == "tool_search":
                query = str(tool_args.get("query") or "")
                self.recorder.search_queries.append(query)
                self.recorder.tool_audits.append(
                    ToolAuditRecord(
                        tool_name=tool_name,
                        args=tool_args,
                        allowed=True,
                        status="SEARCH",
                        summary=f"动态检索关键词：{query}",
                    )
                )
            return handler(request)

        if not is_tool_allowed(tool_name, ctx.role, self.specs_by_name):
            return self._deny_tool_call(
                tool_name=tool_name,
                tool_args=tool_args,
                tool_call_id=tool_call_id,
                ctx=ctx,
                response_tool_name=tool_name,
            )

        result = handler(request)
        self.recorder.tool_audits.append(
            ToolAuditRecord(
                tool_name=tool_name,
                args=tool_args,
                allowed=True,
                status="OK",
                summary="RBAC 鉴权通过并执行成功",
            )
        )
        return result


def build_metrics_probe(recorder: OpsMetricsRecorder) -> AgentMiddleware[Any, OpsUserContext]:
    """置于 `ToolSearchMiddleware` 内层的最内圈探针，统计每轮实际绑定工具与 Token 节省率。"""

    @wrap_model_call(name="ops_binding_metrics_probe")
    def ops_binding_metrics_probe(
        request: ModelRequest[OpsUserContext],
        handler: Any,
    ) -> Any:
        bound_tools = [t for t in (request.tools or []) if isinstance(t, BaseTool)]
        bound_names = [t.name for t in bound_tools]
        bound_tokens = estimate_tool_schema_tokens(bound_tools)
        full_tokens = max(recorder.full_catalog_tokens, 1)
        saved_pct = round(max(0.0, (1.0 - bound_tokens / full_tokens) * 100.0), 1)
        recorder.turn_snapshots.append(
            TurnBindingSnapshot(
                turn=len(recorder.turn_snapshots) + 1,
                model_label=describe_chat_model(request.model),
                bound_tool_names=bound_names,
                bound_tool_count=len(bound_names),
                estimated_bound_tokens=bound_tokens,
                full_catalog_tokens=recorder.full_catalog_tokens,
                token_saved_pct=saved_pct,
            )
        )
        return handler(request)

    return ops_binding_metrics_probe


# endregion rbac-guard
