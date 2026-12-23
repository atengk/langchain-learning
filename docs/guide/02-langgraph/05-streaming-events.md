---
title: Lab 05 · 多模式流式输出与自定义事件
sidebarTitle: Lab 05 · 多模式流式输出
order: 5
description: 基于 LangGraph 1.3 四通道原生流式协议（messages、updates、tools、custom）构建实时进度日志排障终端，实战 get_stream_writer、ToolRuntime.emit_output_delta 与同步/异步双入口消费。
---

# Lab 05 · 多模式流式输出与自定义事件

## 1. 业务场景与交付目标

当生产环境的 SRE 故障排障 Agent 需要依次拉取应用日志、检索数据库慢查询、查询监控连接池水线再综合生成根因报告时，如果整条链路只能等 `graph.invoke(...)` 跑完 5 秒后才一次性吐出黑盒结果，值班工程师既看不到当前卡在哪个工具、也无法实时捕捉某路监控源超时降级的瞬间，前端页面更无法做出逐 Token 打字机与阶段进度条体验。

本实验单元（`lab-05-streaming-events`）围绕**生产 API 延迟飙升实时排障终端**微场景，交付一条基于 **LangGraph 1.3 四通道原生流式协议**的同步/异步排障管线：

- **四通道协同拆流**：单次调用 `stream(..., stream_mode=["messages", "updates", "tools", "custom"])`（及异步 `astream`）同步捕获四类解耦事件，不再把进度、日志与正文混杂在同一段模型输出中；
- **`custom` 业务阶段进度**：图节点内通过 `get_stream_writer()` 发射结构化进度载荷（`15% -> 40% -> 85% -> 100%`）；
- **`tools` 原生工具增量与异常生命周期**：排障 `@tool` 内调用 LangGraph 1.3 原生 `ToolRuntime.emit_output_delta(...)` 逐批输出扫描片段，完整观测 `tool-started` → `tool-output-delta` → `tool-finished` 及故障场景的 `tool-error`；
- **`messages` 节点级精准过滤与聚合**：演示为何必须过滤 `AIMessageChunk` 与来源节点（剔除 `ToolMessage` 回显与空工具调用块），并通过增强后的增量流式 `ScriptedToolChatModel` 实现 100% 离线确定性回归；
- **面向静态可读性的追加式终端视图**：提供 `lab-05-stream-diag` Rich CLI（支持同步/异步切换与 `incident`/`tool-error` 双场景），不依赖清屏覆写即可完整留存事件时间线与通道计数汇总。

### 一键运行命令

```bash
# 1. 运行离线确定性回归测试（含同步 stream 与异步 astream 四通道断言）
uv run pytest labs/lab-05-streaming-events -v

# 2. 真实百炼实跑（同步 stream）：全链路日志/慢查询/连接池四通道实时排障
uv run lab-05-stream-diag --scenario incident --tier fast

# 3. 真实百炼实跑（异步 astream）：监控端点 504 触发 tool-error 后自主降级分析
uv run lab-05-stream-diag --scenario tool-error --async-mode --tier fast

# 4. 执行阿里云百炼 qwen3.8-flash 四通道真网冒烟测试
uv run pytest labs/lab-05-streaming-events -m live -v
```

---

## 2. 核心架构图与机制精讲

LangGraph 1.3 的 `Pregel` 运行时在图执行过程中通过回调与 `ContextVar` 将不同语义层次的信号路由到独立流通道，消费端只需在一个循环里按通道解包即可同时驱动进度条、工具日志面板、状态审计与 Token 输出区：

```mermaid
flowchart LR
    subgraph Graph["StateGraph 排障执行图"]
        P["prepare_context<br/>get_stream_writer()"] --> D["diagnose_agent<br/>模型规划 / 根因流式输出"]
        D -->|"含 tool_calls"| T["ToolNode (handle_tool_errors=True)<br/>ToolRuntime.emit_output_delta()"]
        T --> D
        D -->|"无 tool_calls"| F["finalize_report<br/>100% 进度收口"]
    end

    P -.->|"custom 通道"| C1["[CUSTOM] 阶段进度"]
    F -.->|"custom 通道"| C1
    T -.->|"tools 通道"| C2["[TOOL] started / delta / finished / error"]
    D -.->|"messages 通道"| C3["[TOKEN] AIMessageChunk 过滤聚合"]
    Graph -.->|"updates 通道"| C4["[UPDATE] 节点完成状态增量"]

    C1 --> Acc["_StreamAccumulator / Rich CLI"]
    C2 --> Acc
    C3 --> Acc
    C4 --> Acc
```

### 四通道职责与 `version="v1"` vs `"v2"` 协议选型对照

| 维度 | `custom` | `tools` | `updates` | `messages` |
| :--- | :--- | :--- | :--- | :--- |
| **发射源** | 节点/工具内 `get_stream_writer()` | `StreamToolCallHandler` + `ToolRuntime.emit_output_delta` | 每个图节点执行结束 | `BaseChatModel._stream` + 工具消息回显 |
| **典型载荷** | 自定义字典（`stage`/`percent`/`detail`） | `tool-started` / `tool-output-delta` / `tool-finished` / `tool-error` | `{node_name: state_diff}` | `(AIMessageChunk \| ToolMessage, metadata)` |
| **工程要点** | 载荷须可 JSON 序列化，便于透传 SSE | `handle_tool_errors=True` 会先发 `tool-error` 再降级返还错误消息 | 适合驱动节点级审计与 UI 步骤亮灯 | **必须**按 `langgraph_node` 与 `AIMessageChunk` 过滤，防工具报文污染正文流 |

### `version="v1"` vs `version="v2"` 流协议选型对照

| 协议版本 | 多模式返回形态 | 典型消费写法 | 适用场景与权衡 |
| :--- | :--- | :--- | :--- |
| **`version="v1"`（默认）** | `(mode, payload)` 二元组 | `for mode, payload in graph.stream(..., stream_mode=[...])` | 拆包简洁零样板、与既有 LangGraph 客户端 100% 兼容，适合 CLI 与轻量服务 |
| **`version="v2"`** | 结构化 `StreamPart` 字典（含 `type` / `ns` / `data`） | `for part in graph.stream(..., version="v2")` | 统一嵌套子图命名空间与协议级多块 `messages` 事件，适合标准化前端 SSE 网关与类型化事件总线 |

---

## 3. 单一信源分步实现

> 以下全部核心代码均经 VitePress 构建期从通过 `pytest` 校验的真实源码切片直引，确保文档与代码零漂移。

### 步骤 1：定义四通道事件记录、统计计数与排障状态模型

使用 `StreamEventRecord` 统一规整四通道事件（记录序号、毫秒耗时、通道、来源与载荷），并用 `ChannelStats` 单独统计 `ignored_message_events` 以量化过滤掉了多少非报告消息块：

<<< @/../labs/lab-05-streaming-events/src/lab_05_streaming_events/schemas.py#stream-schemas{python}[labs/lab-05-streaming-events/src/lab_05_streaming-events/schemas.py]

### 步骤 2：编写支持 `ToolRuntime.emit_output_delta` 的排障工具集

三个 `@tool` 均通过参数签名 `runtime: ToolRuntime` 自动获注 LangGraph 1.3 运行时上下文，并在执行期间调用 `runtime.emit_output_delta(...)` 逐批输出日志或慢查询命中片段；当 `fail_metrics=True` 时，`fetch_pool_metrics` 在发出首个增量片段后抛出超时异常以触发 `tool-error` 事件：

<<< @/../labs/lab-05-streaming-events/src/lab_05_streaming_events/tools.py#diag-tools{python}[labs/lab-05-streaming-events/src/lab_05_streaming_events/tools.py]

### 步骤 3：组装排障状态机并配置容错 `ToolNode`

`build_stream_diag_graph` 在 `prepare_context`、`diagnose_agent` 与 `finalize_report` 节点中调用 `get_stream_writer()` 推送 `15% -> 40% -> 85% -> 100%` 业务进度，同时对 `ToolNode` 显式保持 `handle_tool_errors=True`，确保工具异常既能在 `tools` 通道实时告警、又能作为错误线索回流模型完成降级分析：

<<< @/../labs/lab-05-streaming-events/src/lab_05_streaming_events/graph.py#build-graph{python}[labs/lab-05-streaming-events/src/lab_05_streaming_events/graph.py]

### 步骤 4：复用同一事件归集器驱动同步 `stream` 与异步 `astream`

通过 `_StreamAccumulator` 将四通道解包、节点过滤与耗时统计收口到单一纯函数状态机，同步 `run_stream_diagnosis` 与异步 `arun_stream_diagnosis` 共享 100% 一致的事件契约并支持外部实时回调 `on_event`：

<<< @/../labs/lab-05-streaming-events/src/lab_05_streaming_events/graph.py#consume-stream{python}[labs/lab-05-streaming-events/src/lab_05_streaming_events/graph.py]

---

## 4. 真实运行与双模视觉实证

以下两组实跑终端图均由 `capture.py` 真实调用阿里云百炼 `qwen3.8-flash` 产出，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏渲染为浅/暗双模 2x 无损 WebP。

### 实证 1：同步流四通道全链路排障（`incident`）

<VpImage
  light="/images/lab-05/stream-incident-light.webp"
  dark="/images/lab-05/stream-incident-dark.webp"
  alt="Lab 05 incident 场景同步四通道流式排障终端图：展示 CUSTOM、TOOL、TOOL Δ、UPDATE 与 TOKEN 全链路时间线及统计表"
  caption="实跑 incident 场景（sync stream）：完整呈现 15%->100% 业务进度、3 个工具共 7 条增量片段与 58 块增量 Token 聚合"
/>

重点剖析上图时间线与统计表中的 3 处关键实证：

1. **三类工具增量实时可见**：日志流依次清晰呈现 `scan_service_logs`、`inspect_slow_queries` 与 `fetch_pool_metrics` 各自的 `tool-started` → 多条 `tool-output-delta`（黄色 `[TOOL Δ]`）→ `tool-finished`。
2. **`messages` 过滤精准有效**：底部汇总表完整统计有效文本分片块数，并拦截过滤非正文回显（包括工具调用空内容块与 `ToolNode` 产出的 `ToolMessage`），避免原始 JSON 串污染根因报告面板。
3. **四通道时序自然交织**：`15% -> 40%` 进度先于工具调用发射，`65%` / `85%` 进度在工具返回后触发并立即衔接 `diagnose_agent` 的逐块 Token 流，最后由 `finalize_report` 发出 `100%` 收口。

### 实证 2：异步流并发工具异常捕获与自主降级（`tool-error --async-mode`）

<VpImage
  light="/images/lab-05/stream-tool-error-light.webp"
  dark="/images/lab-05/stream-tool-error-dark.webp"
  alt="Lab 05 tool-error 场景异步流排障终端图：展示异步工具并发增量交错、红色 TOOL! 504 异常事件与模型自主补查降级结论"
  caption="实跑 tool-error 场景（async astream）：异步并发工具增量实时交错，序号 10 捕获红色 tool-error 后模型自主补查慢查询并输出降级根因报告"
/>

重点剖析异步容错链路：

- **异步工具并发交错流**：在 `async astream` 下，多个工具的 `tool-output-delta` 按真实到达顺序实时交错追加输出；
- **`tool-error` 告警与优雅降级并存**：当 `fetch_pool_metrics` 抛出 `504 Gateway Timeout` 时，红色 `[TOOL! ]` 立即在 `tools` 通道告警，但因 `ToolNode(handle_tool_errors=True)` 接住异常回传给模型，模型自主补调 `inspect_slow_queries` 并流式聚合出包含降级说明的完整根因与止血建议。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_stream_diagnosis.py` 中，借助公共底座包 `langchain_learning.testing` 增强后的 `ScriptedToolChatModel(..., stream_chunk_size=8)`，4 项离线单测 100% 脱离外网确定性覆盖：

- **同步四通道闭环**：断言 `custom` 进度单调升至 `100%`、`tools` 完整捕获 `started`/`delta`/`finished`、`updates` 记录全部节点变更、`messages` 产出多块增量切片并完整拼接，且 `on_event` 实时回调条数与终态报告严格一致；
- **异常流与异步流等价性**：分别在同步 `run_stream_diagnosis` 与异步 `arun_stream_diagnosis` 下触发 `tool-error`，验证 `stats.tool_errors == 1` 且模型降级生成最终根因报告。

### 生产高频避坑清单

1. **未过滤 `stream_mode="messages"` 中的 `ToolMessage` 与空块**：LangGraph 的 `messages` 通道不仅推 LLM 生成的 `AIMessageChunk`，还会把 `ToolNode` 写入的 `ToolMessage` 与工具规划阶段的空 `AIMessageChunk` 一并推给消费端；面向前端打字机流时务必同时校验 `langgraph_node`、`isinstance(chunk, AIMessageChunk)` 与非空文本。
2. **自定义流载荷放入不可序列化对象**：虽然本地进程内 `get_stream_writer()` 能传递任意 Python 对象，但一旦接入远程 SSE 网关或 `langgraph dev`（Lab 16），非 JSON 可序列化对象会直接导致序列化崩溃；建议从一开始就约定仅发射扁平 `dict` 载荷。
3. **在静态文档/CI 日志中使用 `Rich.Live` 覆写刷新**：交互式全屏刷新在非 TTY 管道、CI 日志与静态截图采集时会导致中间状态被覆写或残影乱码；排障终端与可审计日志应优先采用追加式（Append-Only）事件流。
4. **误设 `ToolNode(handle_tool_errors=False)` 导致单工具抖动炸毁整条流**：关闭错误捕获会让单个非关键监控工具超时直接中断整个流式会话；对可降级只读工具应保持 `handle_tool_errors=True`，配合 `tools` 通道的 `tool-error` 事件做告警观测与降级汇总。

---

## 6. 动手挑战任务

1. **切换体验 `version="v2"` 结构化流协议**：改造 `_StreamAccumulator` 增加对 `graph.stream(..., stream_mode=STREAM_MODES, version="v2")` 的适配，观察 `StreamPart` 字典（`part["type"]` / `part["data"]`）与 `v1` 元组在解包代码可读性上的差异，并补充一条离线单测。
2. **接入首字延迟（TTFT）监控指标**：在 `_StreamAccumulator` 中记录从流启动到收到第 1 条有效 `messages` 文本分片的时间差 `ttft_ms`，并在 CLI 的四通道计数汇总表中展示，思考“工具调用耗时”与“纯生成首字延迟”该如何拆分度量。
3. **为耗时工具补充取消/超时进度心跳**：在 `fetch_pool_metrics` 模拟重试 2 次再失败的退避过程，每次重试均调用 `runtime.emit_output_delta(...)` 推送重试进度，验证前端消费端无需修改任何代码即可实时看到重试脉搏。
