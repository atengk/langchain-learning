---
title: Lab 14 · Arize Phoenix、Langfuse v5 断点串联与 OTel 可观测
sidebarTitle: Lab 14 · 全链路可观测追踪
order: 14
description: 基于公共双隔离观测上下文（OpenInference + Langfuse v5），以发布前变更巡检与人工审批微场景实证慢节点耗时定位、瞬态重试追踪、跨中断单 Trace 串联与零外网 OTel 内存脱敏断言。
---

# Lab 14 · Arize Phoenix、Langfuse v5 断点串联与 OTel 可观测

## 1. 业务场景与交付目标

当 AI Agent 从单轮脚本演进到包含多步工具调用、瞬态故障重试与**人工介入（Human-in-the-Loop）**审批的生产状态机时，仅靠终端日志很快会陷入三类典型盲区：

1. **慢节点与重试黑盒化**：一次变更巡检耗时 4 秒，究竟是模型推理慢、某个数据库锁表诊断工具拖慢，还是金丝雀健康探针触发了隐式重试？缺乏结构化 Span 耗时瀑布图时，优化只能靠猜；
2. **跨中断链路断裂**：审批门控通过 `interrupt()` 暂停数分钟甚至数小时，恢复时以 `Command(resume=...)` 重新进入图执行。若未绑定确定性 `trace_id`，审批前巡检与审批后签发会被拆成两条孤立 Trace，事后审计无法串联同一工单全貌；
3. **多后端串扰与凭据外泄风险**：OpenInference（Arize Phoenix）与 Langfuse v5 底层均基于 OpenTelemetry SDK。若共享同一全局 `TracerProvider`，既会引发跨后端重复上报与同进程测试污染，又极易将提示词或异常堆栈中的明文密钥、私有 IP 同步泄露至观测后台。

本**实验单元（Lab）**（`lab-14-observability-tracing`）围绕**发布前变更巡检与人工审批慢节点诊断**真实微场景，基于公共底座的双隔离**观测上下文（Observability Context）**（`open_observability`）与**检查点（Checkpointer）**工厂（`open_checkpointer`）交付四项核心能力：

- **可观测 6 节点状态机**：串联快速配置核查 `check_release_manifest`、可控延迟慢诊断工具 `profile_db_migration_lock`（CLI 默认 `250ms`）、受 LangGraph `RetryPolicy` 驱动先失败 1 次再恢复的金丝雀探针 `probe_canary_health`、LLM 风险研判、`interrupt()` 审批门控与恢复签发节点；
- **双隔离 OTel 架构与全链路脱敏**：分别为 OpenInference（OTLP HTTP `/v1/traces` → Arize Phoenix）与 Langfuse v5 分配独立 `TracerProvider`，在属性与异常事件导出前强制经 `redact_text` 清洗，退出上下文时自动冲刷、卸载并清理 `LangfuseResourceManager` 实例缓存；
- **跨中断单 Trace 串联**：通过 `session.build_langchain_config(thread_id=...)` 基于 `Langfuse.create_trace_id(seed=thread_id)` 将审批前与 `Command(resume=...)` 恢复后两轮分离执行无缝聚合为同一条 32 位十六进制 Trace；
- **零外网 OTel 内存回归断言**：通过 `open_observability(capture_in_memory=True, export_remote=False)` 在默认离线 `pytest` 中确定性断言 Span 父子层级、慢工具归因、跨中断 `trace_id` 一致性与敏感信息零泄露。

### 前置依赖与一键运行命令

- **前置依赖**：Python 3.12+（默认 3.13）、已完成根目录 `uv sync --all-packages`；默认离线回归零外部依赖，真网实跑需在 `.env` 配置 `DASHSCOPE_API_KEY`（可选按需配置 `PHOENIX_COLLECTOR_ENDPOINT` 与 `LANGFUSE_*`，详见 [环境配置契约](/reference/env-contract)）。

```bash
# 1. 查看环境脱敏状态（确认 phoenix_observability / langfuse_observability 状态位）
uv run lc-doctor

# 2. 运行 5 项离线确定性单测（零外网校验 Span 层级、慢工具归因、跨中断 Trace 与脱敏）
uv run pytest labs/lab-14-observability-tracing -v

# 3. 零外网运行 CLI 离线断言模式（自动注入模拟敏感词验证双后端零泄露）
uv run lab-14-trace --scenario offline-assert --slow-ms 30

# 4. 真实百炼实跑慢节点诊断（按 .env 自动上报 Phoenix 与 Langfuse）
uv run lab-14-trace --scenario diagnose --tier fast --slow-ms 250

# 5. 运行真网冒烟测试（验证百炼模型 + 跨中断单 Trace 串联）
uv run pytest labs/lab-14-observability-tracing -m live -v
```

---

## 2. 核心架构图与机制精讲

下方架构图展示了公共**观测上下文（Observability Context）**如何通过两套彼此隔离的 `TracerProvider` 同时承接 Arize Phoenix 与 Langfuse v5，并在导出前完成强制脱敏与退出清理：

```mermaid
flowchart LR
    Graph["Lab 14 发布巡检状态机<br/>Round 1 (interrupt) + Round 2 (resume)"]
    Ctx["open_observability()<br/>双隔离观测上下文"]
    OI["OpenInference 独立 TracerProvider<br/>LangChainInstrumentor"]
    LF["Langfuse v5 独立 TracerProvider<br/>CallbackHandler + 确定性 trace_id"]
    RedOI["_RedactingSpanExporter<br/>属性与事件脱敏"]
    RedLF["mask_otel_spans +<br/>_RedactingSpanExporter"]
    PX["Arize Phoenix<br/>OTLP HTTP /v1/traces"]
    LFUI["自托管 Langfuse v3+<br/>/api/public/otel/v1/traces"]
    Mem["InMemorySpanExporter<br/>离线 pytest 断言与耗时分析"]

    Graph --> Ctx
    Ctx --> OI
    Ctx --> LF
    OI --> RedOI
    LF --> RedLF
    RedOI --> PX
    RedOI --> Mem
    RedLF --> LFUI
    RedLF --> Mem
```

### 主流可观测后端定位对照表

| 对比维度 | Arize Phoenix（OpenInference） | 自托管 Langfuse（服务端 v3+ / SDK v5） | LangSmith（可选延伸） |
| :--- | :--- | :--- | :--- |
| **本仓库主线定位** | **主线首选（零登录本地/内网）**：开箱查看完整 OpenInference Span 瀑布图与慢节点占比 | **主线并轨（团队持久化与跨中断审计）**：按 `thread_id` 确定性归并多轮 HITL 执行为单条 Trace | **可选延伸（文末简述）**：官方云端托管与 Studio 联动，默认 `LANGSMITH_TRACING=false` 关闭 |
| **传输协议与依赖** | 轻量 OTLP HTTP/Protobuf（`6006/v1/traces`，拒绝 `:4317` gRPC，免 `grpcio`） | OTLP HTTP（`/api/public/otel/v1/traces`）+ REST `auth_check()` | LangSmith 专有异步上报协议 |
| **挂载机制** | `LangChainInstrumentor().instrument(tracer_provider=oi_tp)` 自动插桩 | `CallbackHandler(public_key=..., trace_context={"trace_id": ...})` 显式绑定 `lf_tp` | 环境变量 `LANGSMITH_TRACING=true` 全局触发 |
| **离线回归支持** | 原生挂载 `InMemorySpanExporter` 零外网断言父子层级与耗时 | 传入自定义 `span_exporter=InMemorySpanExporter()` 零外网断言 `trace_id` 一致性 | 偏重在线控制台，离线单测依赖自定义拦截 |

---

## 3. 单一信源分步实现

> 以下核心代码均在文档构建期从通过全量 `pytest` 校验的真实 Python 源码切片直引，杜绝正文与代码漂移。

### 步骤 1：公共底座双隔离观测上下文与退出清理

公共包 `langchain_learning` 的 `open_observability` 通过 `ExitStack` 统一管理两套互不共享的 `TracerProvider`：既避免抢占全局 OTel 单例导致跨后端重复上报，又在退出时按 LIFO 顺序依次执行 `flush()`、`shutdown()`、卸载 `LangChainInstrumentor` 并显式清理 `LangfuseResourceManager._instances` 实例缓存：

<<< @/../packages/shared/src/langchain_learning/observability.py#observability-context{python}[packages/shared/src/langchain_learning/observability.py]

### 步骤 2：三件套确定性巡检工具（慢节点 + 受控瞬态故障）

为在火焰图中形成清晰对比，我们将 `profile_db_migration_lock` 的延迟设为可配置参数 `slow_delay_ms`（CLI 实跑 `250ms`，单元测试调低至 `10–40ms` 保持秒级回归），并让 `probe_canary_health` 在前 `canary_fail_times` 次调用确定性抛出 `TransientCanaryError`：

<<< @/../labs/lab-14-observability-tracing/src/lab_14_observability_tracing/tools.py#lab14-tools{python}[labs/lab-14-observability-tracing/src/lab_14_observability_tracing/tools.py]

### 步骤 3：6 节点发布巡检状态机与 `RetryPolicy` / `interrupt` 集成

`build_release_audit_graph` 为 `probe_canary` 挂载 LangGraph 原生 `RetryPolicy(retry_on=TransientCanaryError)`，使瞬态故障与重试恢复自然表现为相邻的 `ERROR` 与 `OK` Span；`approval_gate` 则只做纯审批中断，根据人工恢复结果通过 `Command(goto=...)` 精确路由至下游签发节点或直接驳回收口：

<<< @/../labs/lab-14-observability-tracing/src/lab_14_observability_tracing/graph.py#lab14-graph{python}[labs/lab-14-observability-tracing/src/lab_14_observability_tracing/graph.py]

### 步骤 4：跨中断双轮编排与 OTel 内存 Span 归因分析

`run_observability_diagnosis` 在同一 `thread_id` 下分别执行 Round 1（暂停于 `interrupt`）与 Round 2（`Command(resume=...)` 签发完成），两轮均通过 `obs_session.build_langchain_config(thread_id=...)` 注入同一个确定性 `trace_id`，最后从捕获的 `ReadableSpan` 中提炼 TOP 慢节点分布与脱敏零泄露结论：

<<< @/../labs/lab-14-observability-tracing/src/lab_14_observability_tracing/diagnosis.py#lab14-diagnosis{python}[labs/lab-14-observability-tracing/src/lab_14_observability_tracing/diagnosis.py]

---

## 4. 真实运行与双模视觉实证

以下两组 2x 无损 WebP 双模视觉实证均由 `labs/lab-14-observability-tracing/capture.py` 真实调用阿里云百炼 `qwen3.8-flash`，同步上报本地零登录 Arize Phoenix `23.2.0` 与自托管 Langfuse，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏全自动产出。

### 实证 1：真实百炼慢节点诊断与跨中断串联 CLI 报表

<VpImage
  light="/images/lab-14/trace-diagnose-light.webp"
  dark="/images/lab-14/trace-diagnose-dark.webp"
  alt="Lab 14 真实百炼 CLI 终端图：展示 ChatOpenAI 1987.31ms 与 1407.78ms、慢工具 profile_db_migration_lock 252.53ms、probe_canary_health 4.92ms ERROR 与 1.81ms OK 重试恢复、16 条 Span 以及跨中断 UNIFIED 核验"
  caption="实跑 diagnose：阿里云百炼 qwen3.8-flash 全链路耗时分布、BOTTLENECK 慢工具归因、RetryPolicy 重试恢复与 Langfuse 跨中断 UNIFIED 校验"
/>

重点剖析上图关键观测数据：

- **LLM 与慢工具耗时量化对比**：两轮 `ChatOpenAI`（Round 1 风险研判 `1987.31ms / 54.4%` + Round 2 签发通告 `1407.78ms / 38.5%`）占据端到端推理主体，而在 3 个本地巡检工具中，`profile_db_migration_lock` 以 `252.53ms`（占叶子操作 `6.9%`）成为最显著的工具侧瓶颈（`BOTTLENECK`），远远高出 `check_release_manifest` 的毫秒级基线；
- **瞬态故障重试完全透明**：第 4、5 行清晰并列展示 `probe_canary_health` 的两次真实尝试——首轮 `4.92ms` 标红 `ERROR`（触发 `TransientCanaryError`），紧接着由 LangGraph `RetryPolicy` 自动重试并在 `1.81ms` 内转为 `OK`（`attempts=2, retries=1`）；
- **跨中断双后端一致闭环**：OpenInference 与 Langfuse v5 各自捕获 `16` 条隔离 Span（零串扰重复），Round 1 与 Round 2 均精准归入同一条确定性 Trace `589670e2c7c16f88bef3d36386402058`（`UNIFIED`），且全部导出属性与异常事件通过脱敏核验（`PASS`）。

### 实证 2：Arize Phoenix 真实双模 Trace 瀑布详情图

<VpImage
  light="/images/lab-14/phoenix-trace-light.webp"
  dark="/images/lab-14/phoenix-trace-dark.webp"
  alt="Arize Phoenix 23.2.0 亮暗双模 Trace 详情瀑布图：展示 Trace ID 589670e2c7c16f88bef3d36386402058 内 Round 1 的 profile_db_migration_lock 252ms、probe_canary 红叉重试、synthesize_audit 1.9s 与 Round 2 的 release-audit-resume 1.4s 完整层级与审批恢复 Input/Output"
  caption="Arize Phoenix 23.2.0 实采双模瀑布图（通过 localStorage['arize-phoenix-theme'] 自动适配浅/暗主题）：单条 Trace 完整呈现慢节点、红叉瞬态重试与人工批准恢复载荷"
/>

结合 Phoenix 瀑布详情页逐层验证后端遥测质量：

- **父子层级与红叉重试一目了然**：左侧 Span 树清晰展示 `profile_migration (255ms) → profile_db_migration_lock (252ms)`、`probe_canary ✕ (12ms) → probe_canary_health ✕ (4ms)` 紧接成功重试 `probe_canary (5ms) → probe_canary_health (1ms)`，以及 `synthesize_audit (1.9s) → ChatOpenAI (1.9s · 418 tokens)` 与 `approval_gate (6ms)`；
- **跨中断全链路同屏可查**：下方紧随恢复阶段 `release-audit-resume (1.4s) → approval_gate (0ms) → issue_release (1.4s) → ChatOpenAI (1.4s · 221 tokens)`，右侧面板直接呈现 `Command(resume=...)` 的人工审批输入（`reviewer: "sre-lead"`）与最终发布输出，故障排查无需跨多条 Trace 手工拼接。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `labs/lab-14-observability-tracing/tests/test_observability_tracing.py` 中，5 项默认离线单测全部通过 `monkeypatch` 隔离宿主机环境变量，结合**离线测试替身（Offline Test Double）**（`ScriptedToolChatModel`）与 `open_observability(capture_in_memory=True, export_remote=False)` 在 4 秒内确定性验证全部可观测契约：

- **状态机与重试边界**：覆盖人工 `approve` 放行签发、`reject` 直接终止跳过 Round 2 模型调用，以及 `canary_attempts == 2` / `canary_retries == 1`；
- **Span 树与慢节点回归**：直接断言捕获到带 `has_parent=True` 的父子层级 Span，且 `slowest_tool_name == "profile_db_migration_lock"`；
- **跨中断 `trace_id` 与脱敏红线**：向 `change_summary` 与模型输出刻意注入模拟密钥、带密码连接串与非回环外部 IPv4，扫描双后端全部 `attributes` 与 `events`，确保零明文残留且 `round1_langfuse_trace_ids == round2_langfuse_trace_ids == [expected_trace_id]`。

### 高频生产避坑清单

1. **严禁让 OpenInference 与 Langfuse 共享全局 `TracerProvider`**：否则每次 LangChain 调用都会触发双重插桩、重复计费并污染相邻单元测试；始终使用公共 `open_observability` 的双隔离 Provider 架构。
2. **防范 Langfuse v5 `LangfuseResourceManager` 单例缓存陷阱**：实测 `langfuse 5.3.0` 按 `public_key` 缓存已关闭实例，若同一进程先后打开两次观测上下文且未清理 `_instances`，第二次会静默丢失全部 Span；公共上下文已在退出阶段自动完成安全清理。
3. **坚持 OTLP HTTP `/v1/traces` 与局域网代理绕过**：避免引入重型 `grpcio` 扩展或误填 `:4317` gRPC 端口；在 Windows 开启系统代理的开发机上访问局域网 Phoenix / Langfuse 时，公共底座会自动对本机与私网地址禁用代理（`trust_env=False`），截屏流水线亦提供 `--no-proxy` 开关。
4. **不要漏掉 `span.events` 异常堆栈脱敏**：仅靠属性级 `mask_otel_spans` 无法清洗记录在 Span `events` 中的异常消息（如带密码连接串报错）；公共底座在双后端均叠加了 `_RedactingSpanExporter`，同步清洗 `attributes` 与 `events`。
5. **留意目标 Phoenix 的鉴权策略**：本地开发推荐零登录单进程模式；若内网共享 Phoenix 开启了 Bearer 鉴权（`PHOENIX_ENABLE_AUTH=true`），需同步通过标准 `OTEL_EXPORTER_OTLP_HEADERS` 注入令牌，否则无令牌上报会被服务端 `401` 拒绝。

### 可选延伸：LangSmith 免费层与云端追踪

本教程主线坚持零付费、零静默外泄原则，因此默认在 `.env.example` 将 `LANGSMITH_TRACING=false` 关闭。若团队已使用 LangChain 官方托管生态，只需在本地 `.env` 填入 `LANGSMITH_TRACING=true`、`LANGSMITH_API_KEY` 与 `LANGSMITH_PROJECT`，无需改动任何 Lab 源码即可将同一套 LangGraph 状态机同步接入 LangSmith 免费层与云端 Studio 调试视图（生产使用前同样建议配置自定义脱敏回调以保护隐私字段）。

---

## 6. 动手挑战任务

1. **慢节点告警阈值门禁**：在 `TraceDiagnosisReport` 中新增 `slow_budget_exceeded: bool` 字段与 `slow_budget_ms` 参数（默认 `200ms`）；当任一 `TOOL` Span 耗时超过阈值时在 CLI 输出醒目告警，并在离线单测中分别验证 `slow_delay_ms=10`（通过）与 `slow_delay_ms=40`（触发告警，配 `slow_budget_ms=25`）。
2. **为审批驳回路径补充跨中断追踪断言**：扩展离线测试，验证当人工在 `approval_gate` 选择 `reject` 恢复时，Round 1 与 Round 2 的 Langfuse Span 依然共享同一个确定性 `trace_id`，且 OpenInference 中不出现 `issue_release` Span。
3. **接入自定义业务元数据与会话过滤**：利用 `obs_session.build_langchain_config(..., metadata={"release_window": "off-peak", "env": "prod"})` 为巡检链路打标，并在离线内存 Span 断言中验证自定义元数据既完整保留在 Span 属性中，又对混入其中的模拟凭据完成自动脱敏。
