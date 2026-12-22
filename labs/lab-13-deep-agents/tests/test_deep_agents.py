"""Lab 13 离线确定性回归测试与阿里云百炼真网端到端测试。

严格面向最高公开接缝验证 `deepagents 0.7+` 五大能力与 LangGraph `CompiledSubAgent` 集成：
1. `prepare_workspace`：隔离复制自包含工作区种子，不污染仓库原文件；
2. `build_compliance_auditor_subgraph`：纯确定性 2 节点 LangGraph 审查子图校验合规与不合规草稿；
3. `build_deep_spec_agent` / `run_deep_spec_workflow`：
   - 显式 opt-in `TodoListMiddleware()` 驱动 `write_todos` 更新 `todos`；
   - `SkillsMiddleware` 按需渐进暴露与加载 `/skills/tech-spec-writer/SKILL.md`；
   - 低阈值 `FilesystemMiddleware(tool_token_limit_before_evict=200)` 确定性将历史告警日志
     自动驱逐落盘至 `/large_tool_results/<id>` 并支持分段 `read_file(offset, limit)` 回读；
   - `FilesystemPermission` 拒绝写入 `/inputs/**` 与 `/skills/**`（原文件字节不变），
     放行写入 `/outputs/design-spec.md`；
   - 声明式只读 `SubAgent` + 确定性 `CompiledSubAgent` 协同产出合规设计文档。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from langchain_learning.testing import ScriptedToolChatModel


def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离宿主机环境变量，确保默认离线单测不读取真实 API 密钥。"""
    for key in ("DASHSCOPE_API_KEY", "LLM_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)


def test_prepare_workspace_copies_seed_cleanly(tmp_path: Path) -> None:
    """prepare_workspace 完整复制 /inputs、/skills 与 /outputs 种子且与仓库原目录隔离。"""
    from lab_13_deep_agents import SEED_WORKSPACE_DIR, prepare_workspace

    ws = prepare_workspace(tmp_path / "sandbox-ws")
    assert (ws / "inputs" / "prd-notification-center.md").is_file()
    assert (ws / "inputs" / "legacy-api-inventory.md").is_file()
    assert (ws / "inputs" / "security-compliance-baseline.md").is_file()
    assert (ws / "skills" / "tech-spec-writer" / "SKILL.md").is_file()
    assert (ws / "outputs").is_dir()

    # 防护：严禁将仓库原种子目录或其子目录作为可变沙箱目标
    with pytest.raises(ValueError, match="拒绝以仓库种子目录"):
        prepare_workspace(SEED_WORKSPACE_DIR)


def test_compliance_auditor_subgraph_distinguishes_valid_and_incomplete_specs(
    tmp_path: Path,
) -> None:
    """确定性 2 节点 CompiledSubAgent 审查子图精准区分合规文档与缺章节/缺安全基线草稿。"""
    from deepagents.backends import FilesystemBackend

    from lab_13_deep_agents import (
        DesignAuditResult,
        build_compliance_auditor_subgraph,
        prepare_workspace,
    )

    ws = prepare_workspace(tmp_path / "audit-ws")
    backend = FilesystemBackend(root_dir=ws, virtual_mode=True)
    auditor = build_compliance_auditor_subgraph(backend)

    # 1) 空章节标题草稿（含“脱敏/回滚”标题但无正文）不得误判基线通过（消除标题假阳性）
    (ws / "outputs" / "design-spec.md").write_text(
        "# 通知中心设计草稿\n\n## 1. 背景与非目标\n重构通知系统。\n\n"
        "## 4. 安全与脱敏边界\n\n## 5. 风险与回滚清单\n",
        encoding="utf-8",
    )
    fail_state = auditor.invoke(
        {"messages": [{"role": "user", "content": "请审查 /outputs/design-spec.md"}]}
    )
    fail_res = DesignAuditResult.model_validate(fail_state["structured_response"])
    assert fail_res.passed is False
    assert fail_res.score < 50
    assert len(fail_res.missing_sections) == 2
    assert len(fail_res.missing_guardrails) == 4

    # 2) 完整覆盖 5 大章节与 4 项安全/幂等/审计/回滚基线的文档应 100% 通过
    complete_spec = "\n".join(
        [
            "# 统一企业通知中心（v2）技术设计文档",
            "",
            "## 1. 背景与非目标",
            "整合多渠道投递痛点，明确不承担 IM 实时聊天。",
            "",
            "## 2. 架构方案",
            "采用优先级队列、指数退避限流、60 天 v1 兼容适配层与死信隔离。",
            "",
            "## 3. 接口与数据模型",
            "统一接入请求强校验 idempotency_key 24h 去重窗口与状态追踪。",
            "",
            "## 4. 安全与脱敏边界",
            "对手机号与邮箱等 PII 字段执行不可逆脱敏掩码，审计留存 180 天，密钥走环境变量注入。",
            "",
            "## 5. 风险与回滚清单",
            "支持按租户灰度放量，异常时 60 秒内一键回滚旧直连通道。",
        ]
    )
    (ws / "outputs" / "design-spec.md").write_text(complete_spec, encoding="utf-8")
    pass_state = auditor.invoke(
        {"messages": [{"role": "user", "content": "请复核 /outputs/design-spec.md"}]}
    )
    pass_res = DesignAuditResult.model_validate(pass_state["structured_response"])
    assert pass_res.passed is True
    assert pass_res.score == 100
    assert pass_res.missing_sections == []
    assert pass_res.missing_guardrails == []


def test_deep_agent_offline_workflow_verifies_all_five_mechanisms(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """离线确定性全链路验证：Todo、Skill、大输出落盘回读、权限拒绝、双子代理协同落盘。"""
    from lab_13_deep_agents import run_deep_spec_workflow

    _isolate_env(monkeypatch)
    ws_dir = tmp_path / "deep-agent-offline"
    complete_spec = "\n".join(
        [
            "# 统一企业通知中心（Notification Center v2）技术设计文档",
            "",
            "## 1. 背景与非目标",
            "整合短信、邮件、站内信与 Webhook 渠道，明确非目标：不承担 IM 长连接聊天。",
            "",
            "## 2. 架构方案",
            "采用 P0/P1 优先队列、令牌桶限流、HTTP 429 指数退避、死信补偿与 60 天 v1 兼容层。",
            "",
            "## 3. 接口与数据模型",
            "统一发送接口强要求 idempotency_key（24h 幂等去重窗口）与投递状态追踪。",
            "",
            "## 4. 安全与脱敏边界",
            "对手机号与邮箱等 PII 字段实施不可逆脱敏掩码，密钥走环境变量注入，审计留存 180 天。",
            "",
            "## 5. 风险与回滚清单",
            "按 tenant_id 5%->25%->100% 灰度放量，失败率超 1% 时 60 秒内一键回滚旧直连通道。",
        ]
    )

    analyst_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "sub-read-1",
                        "name": "read_file",
                        "args": {"file_path": "/inputs/prd-notification-center.md"},
                    }
                ],
            ),
            AIMessage(
                content=(
                    "已盘点 /inputs/ 三份资料：需实现四渠道统一路由、P0<=5s 优先队列、"
                    "idempotency_key 24h 去重、60 天 v1 兼容与 180 天 PII 脱敏审计。"
                )
            ),
        ]
    )
    main_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-todo-1",
                        "name": "write_todos",
                        "args": {
                            "todos": [
                                {
                                    "content": "加载 tech-spec-writer 规范与盘点输入",
                                    "status": "in_progress",
                                },
                                {"content": "拉取历史事故日志并分段回读", "status": "pending"},
                                {"content": "撰写设计文档并提交合规审查子图", "status": "pending"},
                            ]
                        },
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-skill-1",
                        "name": "read_file",
                        "args": {"file_path": "/skills/tech-spec-writer/SKILL.md"},
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-analyst-1",
                        "name": "task",
                        "args": {
                            "description": "只读盘点 /inputs/ 需求、存量接口与安全基线并提炼摘要。",
                            "subagent_type": "requirements_analyst",
                        },
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-logs-1",
                        "name": "fetch_historical_incident_logs",
                        "args": {"service": "notification-center"},
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-reread-1",
                        "name": "read_file",
                        "args": {
                            "file_path": "/large_tool_results/call-logs-1",
                            "offset": 0,
                            "limit": 15,
                        },
                    }
                ],
            ),
            # 显式验证越权写入 /inputs/** 与 /skills/** 均被 FilesystemPermission 拒绝
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-deny-input",
                        "name": "write_file",
                        "args": {
                            "file_path": "/inputs/prd-notification-center.md",
                            "content": "SHOULD_BE_DENIED",
                        },
                    },
                    {
                        "id": "call-deny-skill",
                        "name": "write_file",
                        "args": {
                            "file_path": "/skills/tech-spec-writer/SKILL.md",
                            "content": "SHOULD_BE_DENIED",
                        },
                    },
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-write-spec",
                        "name": "write_file",
                        "args": {
                            "file_path": "/outputs/design-spec.md",
                            "content": complete_spec,
                        },
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-audit-1",
                        "name": "task",
                        "args": {
                            "description": "审查 /outputs/design-spec.md 章节与基线。",
                            "subagent_type": "design_compliance_auditor",
                        },
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-todo-2",
                        "name": "write_todos",
                        "args": {
                            "todos": [
                                {
                                    "content": "加载 tech-spec-writer 规范与盘点输入",
                                    "status": "completed",
                                },
                                {"content": "拉取历史事故日志并分段回读", "status": "completed"},
                                {
                                    "content": "撰写设计文档并提交合规审查子图",
                                    "status": "completed",
                                },
                            ]
                        },
                    }
                ],
            ),
            AIMessage(
                content="已完成《统一企业通知中心 v2》设计文档落盘并通过合规审查子图 100/100 校验。"
            ),
        ]
    )

    report = run_deep_spec_workflow(
        workspace_dir=ws_dir,
        main_model=main_model,
        analyst_model=analyst_model,
    )

    # 1) 验证 SkillsMiddleware 已将可用技能注入主代理系统提示词
    first_turn_msgs = main_model.invocations[0]
    system_text = "\n".join(
        str(m.content) for m in first_turn_msgs if getattr(m, "type", "") == "system"
    )
    assert "tech-spec-writer" in system_text

    # 2) 验证五大能力与双子代理全部生效
    assert report.spec_exists is True
    assert report.skill_loaded is True
    assert len(report.evicted_files) >= 1
    assert any("call-logs-1" in path for path in report.evicted_files)
    assert (ws_dir / "large_tool_results" / "call-logs-1").is_file()
    assert report.evicted_reread is True
    assert report.permission_denied_verified is True
    assert set(report.subagents_invoked) == {
        "requirements_analyst",
        "design_compliance_auditor",
    }
    assert report.audit_result is not None
    assert report.audit_result.passed is True
    assert report.audit_result.score == 100
    assert len(report.todos) == 3
    assert all(item.status == "completed" for item in report.todos)

    # 3) 验证只读目录原文件未被越权写入篡改
    assert "SHOULD_BE_DENIED" not in (ws_dir / "inputs" / "prd-notification-center.md").read_text(
        encoding="utf-8"
    )
    assert "SHOULD_BE_DENIED" not in (
        ws_dir / "skills" / "tech-spec-writer" / "SKILL.md"
    ).read_text(encoding="utf-8")


def test_deep_agent_omits_host_shell_execute_and_supports_checkpointer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """黑盒验证沙箱 Deep Agent 拦截宿主机 Shell execute 调用，并兼容注入 Checkpointer。"""
    from langgraph.checkpoint.memory import InMemorySaver

    from lab_13_deep_agents import run_deep_spec_workflow

    _isolate_env(monkeypatch)
    probe_model = ScriptedToolChatModel.from_messages(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-shell-probe",
                        "name": "execute",
                        "args": {"command": "echo should-not-run"},
                    }
                ],
            ),
            AIMessage(content="确认沙箱未提供宿主机 execute 工具。"),
        ]
    )
    report = run_deep_spec_workflow(
        workspace_dir=tmp_path / "no-shell-ws",
        main_model=probe_model,
        analyst_model=ScriptedToolChatModel.from_messages([]),
        checkpointer=InMemorySaver(),
    )

    assert "未提供宿主机 execute" in report.final_message
    # 黑盒观察第 2 轮传入模型的工具反馈：execute 被框架拒绝而非执行
    second_turn_msgs = probe_model.invocations[1]
    tool_errors = [str(m.content) for m in second_turn_msgs if getattr(m, "type", "") == "tool"]
    assert any(
        "not a valid tool" in text.lower() or "error" in text.lower() for text in tool_errors
    )


def test_cli_renders_deep_agent_report_offline(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """验证 lab-13-deep-agent CLI 参数解析与报告渲染（不泄露宿主机绝对路径）。"""
    from lab_13_deep_agents import DeepSpecReport, DesignAuditResult, TodoSnapshot, cli

    _isolate_env(monkeypatch)
    fake_report = DeepSpecReport(
        workspace_dir="C:/secret-host/tmp/lab13-demo-ws",
        output_spec_path="/outputs/design-spec.md",
        spec_exists=True,
        spec_char_count=3200,
        todos=[TodoSnapshot(content="加载规范并撰写文档", status="completed")],
        skill_loaded=True,
        evicted_files=["/large_tool_results/call-1"],
        evicted_reread=True,
        permission_denied_verified=True,
        subagents_invoked=["requirements_analyst", "design_compliance_auditor"],
        audit_result=DesignAuditResult(
            target_path="/outputs/design-spec.md",
            passed=True,
            score=100,
            present_sections=["## 1. 背景与非目标"],
            missing_sections=[],
            missing_guardrails=[],
            summary="/outputs/design-spec.md 审查通过（100/100）。",
        ),
        spec_headings=["## 1. 背景与非目标", "## 2. 架构方案"],
        final_message="完成交付。",
    )
    monkeypatch.setattr(cli, "run_deep_spec_workflow", lambda **_kwargs: fake_report)

    cli.main(["--tier", "smart"])
    output = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
    assert "sandbox://lab13-demo-ws/" in output
    assert "secret-host" not in output
    assert "100/100" in output
    assert "## 1. 背景与非目标" in output


@pytest.mark.live
def test_live_deep_spec_workflow(tmp_path: Path) -> None:
    """阿里云百炼真网端到端测试（主代理 smart + 盘点子代理 fast）：缺密钥自动跳过。"""
    from lab_13_deep_agents import run_deep_spec_workflow
    from langchain_learning.config import get_settings

    settings = get_settings()
    if settings.resolve_llm_api_key() is None:
        pytest.skip("未配置对话模型鉴权密钥（LLM_API_KEY / DASHSCOPE_API_KEY），跳过真网冒烟测试。")

    report = run_deep_spec_workflow(
        workspace_dir=tmp_path / "live-deep-ws",
        main_tier="smart",
        analyst_tier="fast",
        settings=settings,
    )
    assert report.spec_exists is True
    assert report.spec_char_count >= 300
    assert report.skill_loaded is True
    assert len(report.evicted_files) >= 1
    assert report.evicted_reread is True
    assert report.permission_denied_verified is True
    assert "requirements_analyst" in report.subagents_invoked
    assert "design_compliance_auditor" in report.subagents_invoked
    assert report.audit_result is not None
    assert report.audit_result.passed is True
    assert report.audit_result.score == 100
    assert len(report.todos) >= 1
