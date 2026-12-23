---
title: 第 4 篇 · 多智能体与 Deep Agents
sidebarTitle: 第 4 篇 · 多智能体协作
order: 40
description: 从 LangGraph 1.3 强校验人工介入审批与幂等执行拆分，到四大官方多智能体协作拓扑与子图隔离，再到 Deep Agents 0.7 规划、沙箱文件系统与 Skills 集成。
---

# 第 4 篇 · 多智能体与 Deep Agents

在打通单智能体护栏（第 1 篇）、LangGraph 状态机与持久化内核（第 2 篇）以及混合检索与 MCP 生态（第 3 篇）后，本篇聚焦复杂企业交付场景中的**人工介入（Human-in-the-Loop）**、多专家协作与长周期任务编排：

1. **[Lab 11 · 人工介入（HITL）审批门控与幂等执行](/guide/04-multi-agent/11-human-in-the-loop)**：以生产变更与高危操作审批修正为微场景，双轨对比 LangGraph 1.3 原生 `interrupt(response_schema=...)` + `is_invalid_resume` 无损重填 + 独立下游幂等账本执行，以及 LangChain 1.7 `HumanInTheLoopMiddleware(interrupt_mode="per_call", when=...)` 工具级条件门控。
2. **[Lab 12 · 四大官方多智能体协作拓扑与子图隔离](/guide/04-multi-agent/12-multi-agent-patterns)**：完全基于官方现代三层栈原语，在同一技术方案评审微场景下横向实证 `Subagents-as-Tools`、**控制权移交（Handoff）**（`Command.PARENT` + 防自环与 `max_handoffs` 熔断）、`Router + Send` 动态并行扇出聚合与 `Subgraphs` 私有状态零泄漏。
3. **[Lab 13 · 深度智能体（Deep Agent）规划、沙箱文件系统与 Skills 集成](/guide/04-multi-agent/13-deep-agents)**：基于 `deepagents 0.7+` 端到端串联 opt-in `TodoListMiddleware` 规划清单、虚拟沙箱读写权限边界（禁用宿主机 Shell）、低阈值大输出自动落盘与分段回读、`SkillsMiddleware` 渐进式披露以及声明式 `SubAgent` + LangGraph `CompiledSubAgent` 确定性审查子图协同。

> 开始前请确认已完成 [环境准备与全景路线](/guide/getting-started) 中的 `uv sync --all-packages` 与 `.env` 配置。
