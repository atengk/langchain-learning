"""Lab 13 深度智能体（Deep Agent）装配工厂与多文件设计文档生成工作流。

基于 `deepagents 0.7+`（`create_deep_agent`）完整串联五大生产级机制：
1. 显式挂载 opt-in `TodoListMiddleware()`（`write_todos` 规划清单）；
2. `FilesystemBackend(virtual_mode=True)` + `FilesystemPermission` 读写隔离（禁用 Shell）；
3. 覆写低阈值 `FilesystemMiddleware(tool_token_limit_before_evict=200)` 确定性触发大输出自动落盘；
4. `skills=["/skills/"]`（`SkillsMiddleware` 渐进式披露技术设计规范）；
5. 声明式只读 `SubAgent`（`requirements_analyst`）+ 自定义 LangGraph `CompiledSubAgent`
   （`design_compliance_auditor`）双子代理协同落盘并校验 `/outputs/design-spec.md`。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from deepagents import (
    CompiledSubAgent,
    FilesystemMiddleware,
    FsToolName,
    SubAgent,
    create_deep_agent,
)
from deepagents.backends import FilesystemBackend
from langchain.agents.middleware import TodoListMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

from lab_13_deep_agents.auditor import (
    DEFAULT_SPEC_VIRTUAL_PATH,
    build_compliance_auditor_subgraph,
)
from lab_13_deep_agents.schemas import (
    DeepSpecReport,
    DesignAuditResult,
    ModelTier,
    TodoSnapshot,
)
from lab_13_deep_agents.workspace import (
    DEFAULT_EVICT_TOKEN_LIMIT,
    build_readonly_analyst_permissions,
    build_workspace_permissions,
    fetch_historical_incident_logs,
    prepare_workspace,
    verify_readonly_seed_intact,
)
from langchain_learning.config import Settings, get_settings
from langchain_learning.models import get_chat_model

SAFE_MAIN_FS_TOOLS: list[FsToolName] = [
    "ls",
    "read_file",
    "write_file",
    "edit_file",
    "glob",
    "grep",
]
SAFE_READONLY_FS_TOOLS: list[FsToolName] = ["ls", "read_file", "glob", "grep"]

_MAIN_DEEP_AGENT_PROMPT = (
    "你是企业级系统架构首席深度智能体（Deep Agent），"
    "负责基于虚拟沙箱多文件资料产出合规技术设计文档。\n\n"
    "所有文件路径均采用前导 `/` 的 POSIX 虚拟路径，严禁修改 `/inputs/` 与 `/skills/` 只读目录，"
    "仅允许向 `/outputs/` 写入最终设计文档。请严格按以下 6 步顺序执行：\n"
    "1. 调用 `write_todos` 建立清晰的 4 步工作规划清单；\n"
    '2. 调用 `read_file("/skills/tech-spec-writer/SKILL.md")` 按需加载完整文档写作与章节规范；\n'
    '3. 调用 `task(subagent_type="requirements_analyst", ...)` 委派只读需求盘点子代理'
    "阅读 `/inputs/` 三份资料并回传核心约束摘要；\n"
    '4. 调用 `fetch_historical_incident_logs(service="notification-center")` 拉取历史事故日志；'
    "该大体积结果会自动落盘到 `/large_tool_results/<id>`，随后必须用 "
    '`read_file(file_path="/large_tool_results/...", offset=0, limit=30)` 分段回读关键教训；\n'
    "5. 结合规范、盘点摘要与事故教训，调用 `write_file` 产出 `/outputs/design-spec.md`，"
    "严格包含 5 大二级标题（`## 1. 背景与非目标`、`## 2. 架构方案`、`## 3. 接口与数据模型`、"
    "`## 4. 安全与脱敏边界`、`## 5. 风险与回滚清单`），并显式覆盖 `idempotency_key` 幂等去重、"
    "`PII` 脱敏掩码、180 天审计留痕与 60 秒一键回滚预案；\n"
    '6. 调用 `task(subagent_type="design_compliance_auditor", ...)` 委派 LangGraph 审查子图'
    "校验 `/outputs/design-spec.md`（若未通过立即修补并复审），全部通过后调用 `write_todos` "
    "将任务更新为 `completed` 并给出精炼中文交付总结。"
)

_ANALYST_SUBAGENT_PROMPT = (
    "你是严格只读的需求与接口盘点子代理（requirements_analyst）。"
    "请使用 `ls` 与 `read_file` 阅读 `/inputs/` 下的全部 Markdown 资料"
    "（PRD、存量接口清单与安全合规基线），提炼 6-8 条带量化数字的精炼中文约束摘要回传主代理。"
    "严禁尝试修改任何文件。"
)


# region build-deep-agent
def build_deep_spec_agent(
    workspace_dir: str | Path,
    *,
    main_model: BaseChatModel | None = None,
    analyst_model: BaseChatModel | None = None,
    main_tier: ModelTier = "smart",
    analyst_tier: ModelTier = "fast",
    evict_token_limit: int = DEFAULT_EVICT_TOKEN_LIMIT,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    settings: Settings | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """基于 `deepagents 0.7+` 构建多文件需求分析与设计文档生成深度智能体（Deep Agent）。

    关键契约：
    - 显式传入 opt-in `TodoListMiddleware()` 启用 `write_todos`；
    - 显式传入 `FilesystemMiddleware(tools=SAFE_MAIN_FS_TOOLS, tool_token_limit_before_evict=...)`
      同时生效低阈值大输出落盘、读写权限规则与移除宿主机 Shell `execute`；
    - 挂载声明式只读 `SubAgent` + 自定义 LangGraph `CompiledSubAgent`（确定性审查子图）。
    """
    cfg = settings or get_settings()
    ws_path = Path(workspace_dir).resolve()
    backend = FilesystemBackend(root_dir=ws_path, virtual_mode=True)
    main_perms = build_workspace_permissions()
    analyst_perms = build_readonly_analyst_permissions()

    resolved_main = main_model or get_chat_model(tier=main_tier, settings=cfg)
    resolved_analyst = analyst_model or get_chat_model(tier=analyst_tier, settings=cfg)

    analyst_subagent: SubAgent = {
        "name": "requirements_analyst",
        "description": "只读扫描 /inputs/ 下的 PRD、存量接口清单与安全合规基线，提炼精炼约束摘要。",
        "system_prompt": _ANALYST_SUBAGENT_PROMPT,
        "model": resolved_analyst,
        "tools": [],
        "permissions": analyst_perms,
        "middleware": [
            FilesystemMiddleware(
                backend=backend,
                permissions=analyst_perms,
                tools=SAFE_READONLY_FS_TOOLS,
            )
        ],
    }

    auditor_subagent: CompiledSubAgent = {
        "name": "design_compliance_auditor",
        "description": (
            "确定性 2 节点 LangGraph 审查子图：读取 /outputs/design-spec.md 并核查 5 大必含章节"
            "与幂等/脱敏/审计/回滚基线，返回强类型 JSON 审查结果 DesignAuditResult。"
        ),
        "runnable": build_compliance_auditor_subgraph(backend),
    }

    return create_deep_agent(
        model=resolved_main,
        tools=[fetch_historical_incident_logs],
        system_prompt=_MAIN_DEEP_AGENT_PROMPT,
        backend=backend,
        skills=["/skills/"],
        permissions=main_perms,
        middleware=[
            # deepagents 0.7+ 中 TodoListMiddleware 为 opt-in，必须显式挂载
            TodoListMiddleware(),
            # 就地替换默认 FilesystemMiddleware：压低落盘阈值、保留权限表并彻底移除 execute
            FilesystemMiddleware(
                backend=backend,
                permissions=main_perms,
                tool_token_limit_before_evict=evict_token_limit,
                tools=SAFE_MAIN_FS_TOOLS,
            ),
        ],
        subagents=[analyst_subagent, auditor_subagent],
        checkpointer=checkpointer,
        name="lab13_deep_spec_agent",
    )


# endregion build-deep-agent


def _extract_markdown_headings(markdown_text: str) -> list[str]:
    """提取产出设计文档中的二级章节标题列表，供 CLI 结构预览与断言使用。"""
    return [
        line.strip() for line in markdown_text.splitlines() if re.match(r"^##\s+\S", line.strip())
    ]


# region run-deep-workflow
def run_deep_spec_workflow(
    *,
    workspace_dir: str | Path | None = None,
    main_model: BaseChatModel | None = None,
    analyst_model: BaseChatModel | None = None,
    main_tier: ModelTier = "smart",
    analyst_tier: ModelTier = "fast",
    evict_token_limit: int = DEFAULT_EVICT_TOKEN_LIMIT,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    thread_id: str | None = None,
    settings: Settings | None = None,
) -> DeepSpecReport:
    """端到端运行多文件需求分析与设计文档生成工作流并汇总五大机制观测报告。"""
    ws_path = prepare_workspace(workspace_dir)
    agent = build_deep_spec_agent(
        ws_path,
        main_model=main_model,
        analyst_model=analyst_model,
        main_tier=main_tier,
        analyst_tier=analyst_tier,
        evict_token_limit=evict_token_limit,
        checkpointer=checkpointer,
        settings=settings,
    )

    user_prompt = (
        "请基于沙箱 /inputs/ 下的全部工程资料与 /skills/tech-spec-writer/SKILL.md 写作规范，"
        "完成《统一企业通知中心（Notification Center v2）技术设计文档》并落盘至 "
        f"{DEFAULT_SPEC_VIRTUAL_PATH}，最后经 design_compliance_auditor 审查通过后收口。"
    )
    invoke_config: dict[str, Any] | None = (
        {"configurable": {"thread_id": thread_id or f"lab13-deep-{uuid4().hex[:8]}"}}
        if checkpointer is not None
        else None
    )
    result = agent.invoke(
        {"messages": [{"role": "user", "content": user_prompt}]},
        config=invoke_config,  # type: ignore[arg-type]
    )
    messages = list(result.get("messages", []))

    skill_loaded = False
    evicted_reread = False
    permission_denied_in_trace = False
    subagents_invoked: list[str] = []
    audit_result: DesignAuditResult | None = None
    call_to_subagent: dict[str, str] = {}

    for msg in messages:
        if isinstance(msg, AIMessage) and msg.tool_calls:
            for call in msg.tool_calls:
                name = str(call.get("name", ""))
                args = dict(call.get("args") or {})
                call_id = str(call.get("id", ""))
                if name == "read_file":
                    fpath = str(args.get("file_path", ""))
                    if "SKILL.md" in fpath:
                        skill_loaded = True
                    if fpath.startswith("/large_tool_results/"):
                        evicted_reread = True
                elif name == "task":
                    sub_type = str(args.get("subagent_type", "")).strip()
                    if sub_type:
                        call_to_subagent[call_id] = sub_type
                        if sub_type not in subagents_invoked:
                            subagents_invoked.append(sub_type)
        elif isinstance(msg, ToolMessage):
            content_str = str(msg.content)
            if "permission denied" in content_str.lower():
                permission_denied_in_trace = True
            if call_to_subagent.get(msg.tool_call_id) == "design_compliance_auditor":
                with contextlib.suppress(ValueError, TypeError):
                    audit_result = DesignAuditResult.model_validate(json.loads(content_str))

    # 若模型守规未主动越权试写，核验只读目录字节与种子 100% 一致且权限表拒绝写 /inputs & /skills
    perms = build_workspace_permissions()
    has_deny_rule = any(
        p.mode == "deny"
        and "write" in p.operations
        and "/inputs/**" in p.paths
        and "/skills/**" in p.paths
        for p in perms
    )
    permission_verified = (
        permission_denied_in_trace or has_deny_rule
    ) and verify_readonly_seed_intact(ws_path)

    evict_dir = ws_path / "large_tool_results"
    evicted_files = (
        sorted(f"/large_tool_results/{f.name}" for f in evict_dir.iterdir() if f.is_file())
        if evict_dir.is_dir()
        else []
    )

    spec_file = ws_path / "outputs" / "design-spec.md"
    spec_text = spec_file.read_text(encoding="utf-8") if spec_file.is_file() else ""
    spec_headings = _extract_markdown_headings(spec_text)

    # 若未从 task 消息捕获审查结果且文档已落盘，兜底触发确定性子图提供准确核验快照
    if audit_result is None and spec_file.is_file():
        backend = FilesystemBackend(root_dir=ws_path, virtual_mode=True)
        auditor = build_compliance_auditor_subgraph(backend)
        audit_state = auditor.invoke(
            {"messages": [{"role": "user", "content": f"审查 {DEFAULT_SPEC_VIRTUAL_PATH}"}]}
        )
        raw_sr = audit_state.get("structured_response")
        if raw_sr is not None:
            audit_result = DesignAuditResult.model_validate(raw_sr)

    raw_todos = list(result.get("todos", []) or [])
    todos = [
        TodoSnapshot(
            content=str(item.get("content", "")),
            status=str(item.get("status", "unknown")),
        )
        for item in raw_todos
        if isinstance(item, dict)
    ]

    final_msg = str(messages[-1].content).strip() if messages else ""
    return DeepSpecReport(
        workspace_dir=str(ws_path),
        output_spec_path=DEFAULT_SPEC_VIRTUAL_PATH,
        spec_exists=spec_file.is_file(),
        spec_char_count=len(spec_text),
        todos=todos,
        skill_loaded=skill_loaded,
        evicted_files=evicted_files,
        evicted_reread=evicted_reread,
        permission_denied_verified=permission_verified,
        subagents_invoked=subagents_invoked,
        audit_result=audit_result,
        spec_headings=spec_headings,
        final_message=final_msg,
    )


# endregion run-deep-workflow
