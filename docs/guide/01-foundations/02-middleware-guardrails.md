---
title: Lab 02 · Middleware 生产护栏与上下文工程
sidebarTitle: Lab 02 · 中间件护栏与上下文
order: 2
description: 基于 LangChain 1.7 内置与自定义 Middleware 构建金融/客服敏感工单洋葱护栏栈，实战 PII 脱敏阻断、重试与主备降级、长对话摘要与工具结果裁剪。
---

# Lab 02 · Middleware 生产护栏与上下文工程

## 1. 业务场景与交付目标

金融客服与合规审计系统把单 Agent 推向生产时，往往第一时间撞上四道硬墙：客户工单与下游接口随时夹带邮箱、银行卡号、手机号甚至身份证号等个人敏感信息（PII）；风控网关与主模型通道偶发 `503`/`504` 抖动直接导致整轮会话崩溃；一笔账户交易流水返回上万字符工具报文迅速撑爆上下文窗口；异常循环推理更会在无人值守时打穿调用预算。如果把 `try/except`、正则替换和暴力历史切片散落写死在业务代码里，不仅难以维护，还极易出现“原文 PII 进了摘要器”或“重试吞掉异常导致降级永不触发”的隐蔽故障。

本实验单元（`lab-02-middleware-guardrails`）围绕**信用卡/账户争议工单客服审计**微场景，交付一条外 → 内分层清晰的 **LangChain 1.7 洋葱护栏管道**：

- **三向 PII 脱敏与红线硬阻断**：组合内置 `PIIMiddleware`（`email` `redact`、Luhn `credit_card` `mask`）与自定义中文正则检测器（`cn_phone` `mask`、`cn_id_card` `block`），打通用户输入、工具返回与模型输出三向防泄露边界；
- **可控成本与循环熔断**：接入 `ModelCallLimitMiddleware` 与 `ToolCallLimitMiddleware`，拦截失控多步循环；
- **长对话压缩与大报文裁剪**：在 PII 脱敏内层挂载 `SummarizationMiddleware` 与 `ContextEditingMiddleware(ClearToolUsesEdit)`，同步治理历史消息膨胀与高体量流水报文；
- **退避重试与主备降级联动**：用 `ModelFallbackMiddleware` 包裹 `ModelRetryMiddleware(on_failure="error")` 与 `ToolRetryMiddleware`，实现工具瞬态超时自愈与主模型故障自动降级；
- **自定义装饰器审计与内层探针**：通过 `@before_agent` / `@after_agent` / `@wrap_tool_call` / `@wrap_model_call` 无侵入采集全链路 `GuardrailEvent` 与实际发往模型的请求副本快照。

### 一键运行命令

```bash
# 1. 运行离线确定性回归测试（无需 API Key 与外网，CI 必过门禁）
uv run pytest labs/lab-02-middleware-guardrails -v

# 2. 真实百炼实跑：敏感工单输入/工具/输出三向 PII 脱敏审计
uv run lab-02-guardrails --scenario pii-audit --tier fast

# 3. 合规红线演练：输入虚构身份证号触发 PIIDetectionError 硬阻断（0 次模型调用）
uv run lab-02-guardrails --scenario pii-block --tier fast

# 4. 真实百炼实跑：工具瞬态超时重试 + 主通道 503 重试耗尽自动降级至 qwen3.8-flash
uv run lab-02-guardrails --scenario resilience --tier fast

# 5. 真实百炼实跑：多轮历史自动摘要 + 18 条交易流水 ClearToolUsesEdit 裁剪
uv run lab-02-guardrails --scenario context-budget --tier fast

# 6. 执行阿里云百炼真网端到端冒烟测试
uv run pytest labs/lab-02-middleware-guardrails -m live -v
```

---

## 2. 核心架构图与机制精讲

LangChain 1.7 的 `create_agent(..., middleware=[...])` 采用严格的**洋葱管道模型**：`before_agent` / `before_model` 按列表从外到内顺序执行，`wrap_model_call` / `wrap_tool_call` 逐层包裹内层调用，`after_model` / `after_agent` 按逆序从内向外收口。本实验将 6 类护栏按如下拓扑嵌套：

```mermaid
flowchart TB
    Req["用户争议工单请求"] --> Audit["1. 自定义审计装饰器<br/>before_agent / after_agent / wrap_tool_call"]
    Audit --> PII["2. 四层 PIIMiddleware<br/>cn_id_card(block) -> email/card/cn_phone"]
    PII --> Limit["3. 成本与循环熔断<br/>ModelCallLimit + ToolCallLimit"]
    Limit --> Ctx["4. 上下文工程（PII 内层）<br/>Summarization + ClearToolUsesEdit"]
    Ctx --> Probe["5. 内层请求探针<br/>wrap_model_call 采集副本快照"]
    Probe --> Fallback["6. 容错层外圈<br/>ModelFallbackMiddleware"]
    Fallback --> Retry["7. 容错层内圈<br/>ModelRetry(on_failure=error) + ToolRetry"]
    Retry --> LLM["模型工厂 / 业务工具"]
```

### 洋葱分层顺序与工程职责对照

| 层次（外 → 内） | 官方原语 / 自定义装饰器 | 核心工程意图 | 顺序放反的后果 |
| :--- | :--- | :--- | :--- |
| **1. 外层审计** | `@before_agent`、`@after_agent`、`@wrap_tool_call` | 记录会话总耗时、脱敏前后对比与最终工具执行结果 | 放进内层会漏掉外层阻断与完整耗时 |
| **2. PII 守门** | 4 × `PIIMiddleware`（`cn_id_card` 置顶） | 先硬阻断身份证号，再对邮箱/卡号/手机号做输入/工具/输出三向脱敏 | 放在摘要之后会把原文 PII 发给摘要模型；`credit_card` 置顶会抢先误伤 18 位身份证号 |
| **3. 调用熔断** | `ModelCallLimitMiddleware`、`ToolCallLimitMiddleware` | 设定单次运行的模型与工具调用硬上限，防死循环 | 放在重试内层会把单次重试计入不同边界 |
| **4. 上下文工程** | `SummarizationMiddleware`、`ContextEditingMiddleware` | 历史超轮次自动摘要；大体积工具结果在请求副本替换为 `[cleared]` | 放在外层会绕过脱敏护栏 |
| **5. 内层探针** | `@wrap_model_call` | 捕获实际送往模型的消息副本，观测 `cleared_tool_messages` 与摘要状态 | 放在 `ContextEditingMiddleware` 外层看不到裁剪结果 |
| **6. 容错降级与重试** | `ModelFallbackMiddleware` → `ModelRetryMiddleware(on_failure="error")` + `ToolRetryMiddleware` | 先对瞬态异常做指数退避重试，耗尽再抛出交由外层降级至备选模型 | 重试沿用默认 `on_failure="continue"` 会吞掉异常，导致主备降级永不触发 |

---

## 3. 单一信源分步实现

> 以下全部核心代码均经 VitePress 构建期从通过 `pytest` 校验的真实源码文件中切片直引，确保文档与工程代码零漂移。

### 步骤 1：定义护栏策略契约与观测报告结构

通过不可变 `GuardrailPolicyConfig` 统一收口各层阈值与开关，并用 `GuardrailRunReport` 与 `ModelCallSnapshot` 将脱敏对比、阻断原因、裁剪工具数与护栏事件结构化暴露给 CLI 与离线测试接缝：

<<< @/../labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/schemas.py#guardrail-schemas{python}[labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/schemas.py]

### 步骤 2：构建带独立故障计数闭包的客服争议工具集

三个内存工具各自精准命中一类生产痛点：`query_dispute_ticket` 返回虚构邮箱、Luhn 仿真卡号与手机号检验工具侧脱敏；`fetch_account_ledger` 生成 18 条高体量交易流水检验上下文裁剪；`verify_risk_policy` 经独立闭包计数器按需抛出瞬态 `TimeoutError` 检验工具退避重试，避免并发与单测之间串台：

<<< @/../labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/tools.py#dispute-tools{python}[labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/tools.py]

### 步骤 3：用官方装饰器实现审计、内层裁剪探针与调用遥测

`build_audit_middlewares` 拆分出“外层审计”和“内层探针/遥测”两组装饰器中间件——其中 `probe_sanitized_model_request` 紧贴 `ContextEditingMiddleware` 内侧执行，得以直接读取 `ToolMessage.response_metadata["context_editing"]["cleared"]` 与 `lc_source == "summarization"` 标记，精确验证上下文工程在请求副本上的真实效果：

<<< @/../labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/middlewares.py#custom-middlewares{python}[labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/middlewares.py]

### 步骤 4：按严格外 → 内顺序组装生产洋葱护栏栈

`build_guardrail_stack` 将 4 条 `PIIMiddleware`、调用次数熔断、摘要与 `ClearToolUsesEdit` 上下文裁剪、以及 `ModelFallbackMiddleware` 外包 `ModelRetryMiddleware(on_failure="error")` + `ToolRetryMiddleware` 编排为单一可组合管线：

<<< @/../labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/middlewares.py#onion-stack{python}[labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/middlewares.py]

### 步骤 5：经模型工厂组装 Agent 并优雅封装合规阻断

`build_guarded_audit_agent` 支持同时注入 `model`、`fallback_model` 与 `summarizer_model`（缺省均走公共**模型工厂（Model Factory）**），`run_guarded_audit` 则统一收口 `PIIDetectionError` 异常并支持通过 `raise_on_block` 在硬抛异常与结构化阻断报告之间自由切换：

<<< @/../labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/agent.py#build-agent{python}[labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/agent.py]

<<< @/../labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/agent.py#run-audit{python}[labs/lab-02-middleware-guardrails/src/lab_02_middleware_guardrails/agent.py]

---

## 4. 真实运行与双模视觉实证

以下三组实跑终端图均经 `uv run lab-02-guardrails` 真实调用阿里云百炼 `qwen3.8-flash`，并由**视觉资产流水线（Visual Asset Pipeline）**自动脱敏渲染为浅/暗双模 2x 无损 WebP（随页面右上角主题无缝切换，点击可放大查验细节）。

### 实证 A：敏感工单输入 / 工具 / 输出三向 PII 脱敏审计

<VpImage
  light="/images/lab-02/guardrails-pii-light.webp"
  dark="/images/lab-02/guardrails-pii-dark.webp"
  alt="Lab 02 敏感工单全链路 PII 脱敏审计真实运行双模终端图"
  caption="阿里云百炼 qwen3.8-flash 实跑：邮箱走 redact、卡号与中文手机号走 mask，全程零明文泄露"
/>

关键输出剖析：
1. **输入侧前置脱敏**：顶部对比清晰呈现——原始输入携带虚构邮箱 `alice.chen@example.test`、Luhn 仿真卡号 `4111-1111-1111-1111` 与虚构手机号 `13800138000`，而发往 `qwen3.8-flash` 的实际文本已全部改写为 `[REDACTED_EMAIL]`、`****-****-****-1111` 与 `****8000`。
2. **工具与输出闭环**：事件表中 `query_dispute_ticket`、`fetch_account_ledger` 与 `verify_risk_policy` 依次完成取证并经过工具侧 PII 脱敏，最终审计答复完整交代了重复扣款证据链与 `RULE-FIN-DUPLICATE-5K` 垫付结论，且全程不回显任何原始敏感字段。

### 实证 B：工具瞬态超时重试与主通道 503 自动主备降级

<VpImage
  light="/images/lab-02/guardrails-resilience-light.webp"
  dark="/images/lab-02/guardrails-resilience-dark.webp"
  alt="Lab 02 工具重试与主模型故障降级真实运行双模终端图"
  caption="阿里云百炼实跑：主通道连续 2 次 503 耗尽重试后自动降级至 qwen3.8-flash，风控工具首调 504 自动重试自愈"
/>

关键输出剖析：
1. **主模型重试耗尽 → 主备降级**：事件 `#2`、`#3` 中主通道代理连续两次抛出 `ConnectionError: 主通道 503 Service Unavailable`，内层 `ModelRetryMiddleware(max_retries=1, on_failure="error")` 完成 1 次重试后将异常上抛，外层 `ModelFallbackMiddleware` 立即在事件 `#4` 接管并切换至真实百炼 `qwen3.8-flash` 完成推理。
2. **工具瞬态超时自愈**：事件 `#8` 中 `verify_risk_policy` 首次触发模拟 `504 Gateway Timeout`，内层 `ToolRetryMiddleware` 经退避重试在事件 `#9` 恢复成功，未中断整轮审计。

### 实证 C：多轮历史自动摘要与 18 条交易流水工具输出裁剪

<VpImage
  light="/images/lab-02/guardrails-context-light.webp"
  dark="/images/lab-02/guardrails-context-dark.webp"
  alt="Lab 02 长对话摘要与交易流水裁剪真实运行双模终端图"
  caption="阿里云百炼 qwen3.8-flash 实跑：6 轮历史首轮即触发摘要压缩，大体积流水在后续轮次副本中被 ClearToolUsesEdit 裁剪"
/>

关键输出剖析：
1. **前置长对话摘要**：初始输入附带 6 条历史对话（共 7 条消息），事件 `#2` 在首轮模型调用前即触发 `SummarizationMiddleware`，将历史浓缩为摘要消息，内层探针快照显示第 1 轮消息数直接降至 `3` 且 `已含摘要 = YES`。
2. **工具结果请求副本裁剪**：调用 `fetch_account_ledger` 返回 18 条高体量流水 JSON 后，后续轮次超过裁剪阈值，事件 `#9` 记录 `ClearToolUsesEdit` 在单次请求副本中将较早的历史工具输出替换为 `[cleared]` 占位符，快照表第 4 轮显示 `已裁剪工具数 = 1`，有效压住上下文膨胀。

---

## 5. 离线回归测试与生产避坑

### 零外网离线确定性单测

借助本实验同步增强的 `ScriptedToolChatModel` 异常注入能力，默认 `uv run pytest` 无需外网与 API Key 即可 100% 确定性验证 PII 三向脱敏、身份证硬阻断、工具重试、主模型重试耗尽触发降级、工具输出副本裁剪、长对话摘要与双层调用次数熔断：

<<< @/../labs/lab-02-middleware-guardrails/tests/test_guardrails_agent.py#offline-tests{python}[labs/lab-02-middleware-guardrails/tests/test_guardrails_agent.py]

### 生产级高频避坑清单

| 高频坑点 | 根因剖析 | 本实验落地的防御做法 |
| :--- | :--- | :--- |
| **`ModelFallbackMiddleware` 永远不触发** | LangChain 1.7 `ModelRetryMiddleware` 默认 `on_failure="continue"`，重试耗尽后会吞掉异常转成错误消息，外层降级中间件收不到异常 | 显式设置 `ModelRetryMiddleware(on_failure="error")`，并确保 `ModelFallbackMiddleware` 严格位于其外层 |
| **原文 PII 泄露进摘要模型或身份证被误判为银行卡** | 摘要器若排在 PII 之前会直接读取明文历史；18 位身份证号若与 `credit_card` 同层且后者在前，可能命中卡号正则 | 将 `PIIMiddleware` 置于 `SummarizationMiddleware` 外层，且把 `cn_id_card(strategy="block")` 放在 4 条 PII 规则最外侧 |
| **断言 `ClearToolUsesEdit` 生效时读图状态扑空** | `ContextEditingMiddleware` 仅在 `wrap_model_call` 中对 `request.messages` 深拷贝裁剪，**不会覆写图状态 `state["messages"]`** | 在 `ContextEditingMiddleware` 内层挂载 `@wrap_model_call` 探针，检查实际送入模型的请求副本与 `response_metadata["context_editing"]["cleared"]` |
| **中文长对话估算 Token 偏低导致裁剪/摘要滞后** | 默认 `count_tokens_approximately` 按英文字符比例估算，纯中文或 JSON 稠密场景存在偏差 | 结合 `trigger=("messages", N)` 与保守字节/Token 阈值，或在中文重负载下向 `ContextEditingMiddleware` / `SummarizationMiddleware` 传入自定义 `token_counter` |
| **故障计数或限流状态在模块全局串台** | 若把模拟工具或故障计数器写成模块级全局变量，并发请求与 pytest 用例会互相污染 | 采用 `build_dispute_tools(...)` 与 `TransientFaultChatModel.wrap(...)` 每次构造独立闭包与计数器实例 |

---

## 6. 动手挑战任务

1. **为 `ContextEditingMiddleware` 接入中文感知 `token_counter`**：在 `middlewares.py` 中编写一个兼顾中文字符（按 ~1.5 Token/字估算）与 ASCII 词项的自定义 `cjk_token_counter`，注入到 `ContextEditingMiddleware(token_counter=...)` 与 `SummarizationMiddleware(token_counter=...)`，补充一条离线单测验证纯中文长流水在更精准的阈值下触发裁剪。
2. **扩展工具输出侧敏感信息差异化策略**：为 `query_dispute_ticket` 新增一个虚构内网工单回调地址字段，挂载内置 `PIIMiddleware("url", strategy="hash", apply_to_tool_results=True)`，观察同一 URL 经 `hash` 策略脱敏后如何保留跨轮次关联追踪能力而不暴露原始域名，并编写对应离线断言。
3. **演练 `ModelCallLimitMiddleware(exit_behavior="error")` 严格熔断模式**：对比 `exit_behavior="end"`（优雅返回超限提示）与 `exit_behavior="error"`（抛出 `ModelCallLimitExceededError` 由调用方捕获并告警）在金融风控网关中的不同取舍，在 `agent.py` 中补充异常捕获统计并在 `test_guardrails_agent.py` 补齐离线回归用例。
