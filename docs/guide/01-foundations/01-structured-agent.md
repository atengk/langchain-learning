---
title: Lab 01 · 工单智能分诊与结构化工具 Agent
sidebarTitle: Lab 01 · 结构化工具 Agent
order: 1
description: 基于 LangChain 1.7 create_agent、模型工厂、强契约 @tool 与 ToolStrategy 打造可自恢复、可离线回归的生产级工单智能分诊 Agent。
---

# Lab 01 · 工单智能分诊与结构化工具 Agent

## 1. 业务痛点与实战目标

线上值班群每天涌入大量非结构化故障告警——工单号常被抄错、根因藏在最近发布的变更单里、而写操作（回滚/限流）又绝不能让模型在未核实负责人前盲目执行。如果仍沿用旧版 `AgentExecutor` 或手写正则从自然语言里扣 JSON，生产中极易出现**工具异常直接崩盘、字段缺失静默失效、换模型供应商要重写全套代码**三大顽疾。

本实验单元交付一个完整可运行、100% 可离线回归的 **工单智能分诊 Agent**（`lab-01-structured-agent`），一次性打通以下生产级工程模式：

- 经由公共包 `langchain_learning` 的无状态 **模型工厂**（Model Factory）统一管理 `fast`（`qwen3.8-flash`）/ `smart`（`qwen4-max`）档位与百炼 `enable_thinking` 参数隔离；
- 编写带 Pydantic 参数校验与**结构化可恢复错误线索**的强契约 `@tool`，让 Agent 在遇到错号时自主修正重试而非抛出异常；
- 基于 LangChain 1.7 官方入口 `create_agent` + `ToolStrategy(TicketTriageResult)` 实现跨厂商 100% 稳定的强类型结构化输出，并对照界定 LCEL（`|`）的轻量适用边界；
- 落地“**离线测试替身（Offline Test Double）CI 强门禁 + `@pytest.mark.live` 阿里云百炼真网冒烟**”双层验证。

### 一键运行命令

```bash
# 1. 运行离线确定性单元测试（无需 API Key 与外网，CI 必过门禁）
uv run pytest labs/lab-01-structured-agent -v

# 2. 真实模型实跑：正常多工具分诊（默认 fast 档 qwen3.8-flash）
uv run lab-01-triage --scenario normal --tier fast

# 3. 真实模型实跑：工单号抄错触发工具错误线索 -> 自主恢复闭环
uv run lab-01-triage --scenario recovery --tier fast

# 4. 切换主力档位或开启百炼深度思考 / 运行 LCEL 单步快筛对照
uv run lab-01-triage --scenario normal --tier smart --thinking
uv run lab-01-triage --scenario lcel

# 5. 执行阿里云百炼真网端到端集成测试
uv run pytest labs/lab-01-structured-agent -m live -v
```

---

## 2. 核心架构与执行时序

本实验采用清晰的四层解耦结构：入口与测试层不直接碰厂商 SDK，编排层专注推理与强类型收口，工具层负责业务校验与可恢复错误返回，底层模型工厂统一治理鉴权、超时、重试与脱敏边界。

<VpImage
  light="/images/lab-01/triage-arch-light.webp"
  dark="/images/lab-01/triage-arch-dark.webp"
  alt="Lab 01 工单智能分诊 Agent 四层分层架构图"
  caption="Lab 01 四层分层架构：入口测试、create_agent 编排、强契约工具与模型工厂清晰解耦"
/>

面对真实值班群“单号抄错”的高频异常，Agent 与工具之间形成如下**查错 → 读线索 → 修正重试 → 交叉取证 → 强类型收口**的完整闭环：

```mermaid
sequenceDiagram
    actor Ops as 值班工程师
    participant Agent as create_agent (LangChain 1.7)
    participant Lookup as lookup_ticket (@tool)
    participant Extra as release / owner 工具
    participant Schema as ToolStrategy (Pydantic)

    Ops->>Agent: 转发错误单号 INC-2026-8420
    Agent->>Lookup: lookup_ticket("INC-2026-8420")
    Lookup-->>Agent: ok=false, TICKET_NOT_FOUND + active_tickets 线索
    Note over Agent: 依据线索与告警特征自主修正单号
    Agent->>Lookup: lookup_ticket("INC-2026-0842")
    Lookup-->>Agent: 返回 payment-gateway P99=4820ms 详情
    Agent->>Extra: 并行查询近期发布与值班负责人
    Extra-->>Agent: v2.4.1 连接池误调低至 10 · 回滚目标 v2.4.0
    Agent->>Schema: 校验并生成 TicketTriageResult
    Schema-->>Ops: 返回强类型 JSON（requires_human_approval=true）
```

### 官方范式选型对照

| 工程需求 | 推荐官方原语（LangChain 1.7 + LangGraph 1.3） | 为什么放弃旧写法 |
| :--- | :--- | :--- |
| 多步工具调用、错误自恢复与强类型收口 | `create_agent` + `ToolStrategy(Schema)` | 旧版 `AgentExecutor` 与 `create_react_agent` 已归档/弃用；`ToolStrategy` 在百炼、Ollama 与离线替身下均无需依赖厂商专有 `json_schema` 接口 |
| 无工具、无循环的单步结构化提取 | LCEL 轻量管道 `prompt \| model.with_structured_output` | 保留 LCEL 作为轻量组合原语，避免给简单分类强套多步循环状态机 |
| 模型实例化与多厂商按档位切换 | 公共模型工厂 `get_chat_model(tier, thinking)` | 集中管控超时、重试与百炼 `enable_thinking` 扩展字段隔离，避免非百炼兼容端点报 `400` |

---

## 3. 单一信源分步工程实现

> 以下所有代码块均由 VitePress 在构建期直接切片引用自通过 `pytest` 校验的真实源码文件，确保文档与代码零漂移。

### 步骤 1：经模型工厂按档位获取无状态模型

在公共底座包 `packages/shared` 中，对话模型统一通过能力档位（`fast` / `smart`）屏蔽底层厂商差异：仅当 `LLM_BASE_URL` 识别为阿里云百炼（`dashscope`）时才注入 `extra_body={"enable_thinking": thinking}`，切换原生 OpenAI、DeepSeek 或本地 Ollama 时零报错。

<<< @/../packages/shared/src/langchain_learning/models.py#model-factory{python}[packages/shared/src/langchain_learning/models.py]

### 步骤 2：定义强类型 Pydantic 输出契约

先把业务需要消费的字段全部落为带明确 `description` 与 `Literal` 枚举约束的 Pydantic 模型——模型在调用 `ToolStrategy` 时会把这些字段描述作为严格协议约束，并在字段校验失败时自动触发重试修正。

<<< @/../labs/lab-01-structured-agent/src/lab_01_structured_agent/schemas.py#triage-schema{python}[labs/lab-01-structured-agent/src/lab_01_structured_agent/schemas.py]

### 步骤 3：编写带可恢复错误边界的强契约 `@tool`

生产环境中**切忌让工具在业务查无记录或参数格式不合法时直接抛未捕获异常**。如下 `lookup_ticket` 在命中非法格式或缺失工单时，返回带 `ok: false`、`error_code` 与 `active_tickets` 纠错线索的结构化 JSON，将“异常处理”转化为 Agent 可理解、可自主修复的观察上下文：

<<< @/../labs/lab-01-structured-agent/src/lab_01_structured_agent/tools.py#tools-contract{python}[labs/lab-01-structured-agent/src/lab_01_structured_agent/tools.py]

### 步骤 4：用 `create_agent` 组装分诊引擎并采集调用轨迹

`build_triage_agent` 显式接收可选 `model` 参数（生产走模型工厂、单测注入离线测试替身），通过 `response_format=ToolStrategy(TicketTriageResult)` 保证最终状态字典中的 `state["structured_response"]` 必定是经过 Pydantic 校验的强类型对象；`run_triage` 同时从消息历史中提取结构化工具调用轨迹，便于审计与后续 Eval 断言。

<<< @/../labs/lab-01-structured-agent/src/lab_01_structured_agent/agent.py#build-agent{python}[labs/lab-01-structured-agent/src/lab_01_structured_agent/agent.py]

<<< @/../labs/lab-01-structured-agent/src/lab_01_structured_agent/agent.py#run-triage{python}[labs/lab-01-structured-agent/src/lab_01_structured_agent/agent.py]

### 步骤 5：对照极简 LCEL 原语定位

当任务只是把一段原始告警文本快速打标、完全不需要查外部工具或多轮纠错时，直接使用 6 行 LCEL 管道即可，清晰划清“轻原语”与“Agent 循环”的职责边界：

<<< @/../labs/lab-01-structured-agent/src/lab_01_structured_agent/agent.py#lcel-primitive{python}[labs/lab-01-structured-agent/src/lab_01_structured_agent/agent.py]

---

## 4. 阿里云百炼真实运行实证

以下两组实跑截图均在本地通过 `uv run lab-01-triage` 真实调用阿里云百炼 `qwen3.8-flash`（`tier="fast"`）并经 `scripts/visual_pipeline.py` 自动脱敏渲染生成（随右上角主题自动切换浅/暗双模，点击可开启高清灯箱）：

### 实证 A：正常多工具交叉取证与强类型输出

<VpImage
  light="/images/lab-01/triage-normal-light.webp"
  dark="/images/lab-01/triage-normal-dark.webp"
  alt="Lab 01 正常多工具工单分诊真实运行双模终端图"
  caption="阿里云百炼 qwen3.8-flash 实跑：依次查工单、查发布、查负责人并输出带溯源的 TicketTriageResult"
/>

关键输出拆解：
1. **多步交叉取证**：Agent 先用 `lookup_ticket` 锁定受影响服务为 `payment-gateway`，随即自动追查 `check_recent_release` 与 `get_service_owner`，在一次调用内拼齐完整时间线（`08:02` 发布缩容连接池 → `08:15` 爆发 HikariPool 超时）。
2. **风险边界守门**：由于建议动作是回滚至 `v2.4.0`（生产写操作），模型按契约准确输出 `"requires_human_approval": true` 并列出全部 3 条 `evidence_sources`，直接为后续第 4 篇的 Human-in-the-Loop 审批网关提供结构化输入。

### 实证 B：错号触发 `TICKET_NOT_FOUND` 与自主纠错恢复

<VpImage
  light="/images/lab-01/triage-recovery-light.webp"
  dark="/images/lab-01/triage-recovery-dark.webp"
  alt="Lab 01 非法工单号触发工具错误线索后自主恢复的双模终端图"
  caption="阿里云百炼 qwen3.8-flash 实跑：首步 INC-2026-8420 触发 RETRY，读取活跃单号线索后自主修正为 INC-2026-0842 完成闭环"
/>

关键输出拆解：
1. **第 1 步受控失败（`RETRY`）**：群内把单号抄反成格式合法的 `INC-2026-8420`，`lookup_ticket` 没有抛出崩溃异常，而是返回 `TICKET_NOT_FOUND` 与活跃工单列表。
2. **第 2–4 步自主恢复（`OK`）**：模型结合用户描述中的“0842 / payment-gateway 连接池”自动将单号纠偏为 `INC-2026-0842` 重试成功，再补齐发布与值班信息，并在最终 `root_cause_summary` 中如实交代了纠错过程。

---

## 5. 离线确定性回归测试与生产避坑清单

### 零外网离线确定性单测

借助公共包提供的 `ScriptedToolChatModel` 离线测试替身，我们可以在无 API Key、无外网的 GitHub Actions CI 中 100% 确定性验证工具绑定顺序、错误恢复分支与 Pydantic 强类型收口：

<<< @/../labs/lab-01-structured-agent/tests/test_triage_agent.py#offline-tests{python}[labs/lab-01-structured-agent/tests/test_triage_agent.py]

### 生产级高频避坑清单

| 高频坑点 | 根因剖析 | 本实验落地的防御做法 |
| :--- | :--- | :--- |
| **工具直接抛异常打断推理** | 未捕获异常在工具节点冒泡会直接中止整轮对话，模型失去自我修正机会 | 业务可预见错误（格式错/查无记录）统一返回含 `ok: false`、`error_code` 与纠错线索的 JSON |
| **盲目依赖 `ProviderStrategy` 导致切厂商报错** | 部分 OpenAI 兼容端点或本地模型不支持服务端严格 `json_schema` + `tools` 混用 | 默认使用 `ToolStrategy(Schema)`，跨阿里云百炼、Ollama、DeepSeek 与离线替身 100% 一致 |
| **把 `enable_thinking` 硬编码进所有 `ChatOpenAI`** | 非百炼兼容端点遇到未知扩展字段直接返回 `400 Bad Request` | 由模型工厂依据 `LLM_VENDOR_HINT` / `LLM_BASE_URL` 仅对百炼端点注入该字段 |
| **裸调 `OpenAIEmbeddings` 调百炼触发 400** | 默认 `tiktoken` 本地预分词会发送整数 token 数组，且默认批次超百炼单批上限 10 条 | 模型工厂强制默认 `check_embedding_ctx_length=False` 与 `chunk_size=10` |
| **离线单测受本机 `.env`/环境变量污染** | 开发者本机常驻真实 `DASHSCOPE_API_KEY`，导致“缺密钥 Fail-Fast”单测本地假失败 | 配置类单测强制用 `pytest.monkeypatch` 隔离全部敏感环境变量，且测试桩避免硬编码类 `sk-` 长串防触发 `gitleaks` |

---

## 6. 动手挑战任务（Lab Challenge）

1. **升级降级兜底测试**：新增一个离线单测与 CLI 场景，输入完全不存在且与活跃工单无关的单号（如 `INC-2025-0001`），验证 Agent 重试上限受控且最终如实输出 `ticket_id="UNKNOWN"`、`requires_human_approval=False`，绝不编造发布版本号。
2. **扩展第四个业务工具并验证并行调用**：在 `tools.py` 中新增只读工具 `get_recent_error_logs(service_name: str, limit: int = 3)`，并在 `TicketTriageResult` 中追加 `sample_error_log: str | None` 字段，运行 `uv run lab-01-triage --scenario normal` 观察工具轨迹表中是否出现并行或串联调用。
3. **跨档位成本与质量对照**：分别使用 `--tier fast`（`qwen3.8-flash`）与 `--tier smart --thinking`（`qwen4-max` 开启深度思考）运行同一复杂故障描述，在 `cli.py` 中补充记录并打印每轮调用的耗时与 `usage_metadata` Token 消耗对比。
