---
title: 03 · 三态人工审批、双重幂等与两段式 SSE 服务化
sidebarTitle: 03 · 三态审批与两段式 SSE
order: 3
description: 打通 OpsPilot 三态强校验人工介入审批与重规划熔断、缓存并发锁加 SQLite 持久账本双重幂等执行、防污染长期记忆门控、Rich 实时流式终端、FastAPI 原生两段式 SSE 网关、零构建双模 Web 控制台以及同源 langgraph dev 入口。
---

# 03 · 三态人工审批、双重幂等与两段式 SSE 服务化

## 1. 业务场景与交付目标

在完成并行遥测排查、Agentic RAG 调研与版本化受控方案规划（[02 · 5 节点主图与 Send 双并行隔离专家子图](/guide/06-capstone/02-multi-agent-rag-mcp)）后，将方案真正落地为生产可用的多端应急平台，必须正面攻克四类高危工程难题：

1. **长耗时人工审批与连接超时冲突**：生产变更审批常耗时数分钟甚至数小时，若靠单条 HTTP 长连接死等审批结果，极易被反向代理与网关超时强拆，造成前后端状态撕裂。
2. **非法审批载荷污染检查点**：操作员若误提交缺少理由的驳回、非白名单字段或越界副本数，若在图内写入脏状态，会直接毁坏该线程的**检查点（Checkpointer）**，导致无法原地重填。
3. **重放与并发触发重复生产变更**：网络抖动、前端连点或检查点重演都可能重复进入变更执行节点；缺乏并发锁与持久账本双重防线将引发同一回滚或扩容被重复下发。
4. **失败或未验证方案污染长期记忆**：被审批驳回中止（`aborted`）或执行后健康复验未通过（`escalated`）的处置记录一旦写进**长期记忆存储（Memory Store）**，会在后续故障线程中误导分诊产生自增强幻觉。

本章完整交付 `OpsPilot` 的后半程执行闭环与多端生产服务化形态：

- **三态强校验审批与熔断**：纯审批无副作用节点 `approval_gate`，基于 LangGraph 1.3 原生 `interrupt(payload, response_schema=...)` 绑定动作级白名单键与值域约束，支持 `approve` / `edit` / `reject`（`replan_count >= 2` 自动熔断）及低置信分流。
- **双重幂等执行与尾段遥测复验**：独立节点 `change_executor` 串联公共 `AsyncCacheBackend` 并发幂等锁与本地 `stdio` `changeops-mcp` SQLite 持久账本，并在同节点尾段调用只读 `telemetry-mcp` 核验服务健康翻转（`critical/degraded -> healthy`）。
- **全终态审计与防污染记忆门控**：`postmortem_writer` 对 `resolved` / `aborted` / `escalated` 统一生成脱敏复盘报告，但严格限定仅 `resolved` 且健康复验通过时写入 `("opspilot", "postmortems", service)`。
- **三端同源交互入口**：Rich 流式交互终端（`opspilot-cli`）、基于 FastAPI 原生 `EventSourceResponse` 的两段式 SSE 网关与零构建亮/暗双模 Web 控制台（`opspilot-serve`），以及与生产网关 100% 同源的 `capstone/langgraph.json`（`langgraph dev`）。

### 一键运行命令

```bash
# 1. 使用真实阿里云百炼跑通 Rich 流式审批、双重幂等执行与长期记忆回写全闭环
uv run opspilot-cli --mode run --scenario standard-rollback

# 2. 零外网离线演练全部 3 条内置剧本与熔断 / 交互审批模式
uv run opspilot-cli --mode run --scenario replan-and-edit --offline
uv run opspilot-cli --mode run --scenario standard-rollback --approval-mode abort-fuse --offline
uv run opspilot-cli --mode run --scenario standard-rollback --approval-mode interactive --offline

# 3. 启动 FastAPI 两段式 SSE 网关与内嵌亮/暗双模 Web 控制台（浏览器访问 http://127.0.0.1:8080/）
uv run opspilot-serve --host 127.0.0.1 --port 8080

# 4. 本地无外网体验 Web 控制台（离线测试替身 + 自动隔离本地存储目录）
uv run opspilot-serve --host 127.0.0.1 --port 8080 --offline

# 5. 使用同源主图启动 LangGraph Studio 本地热重载调试
uv run --directory capstone langgraph dev --no-browser
```

---

## 2. 核心架构图与机制精讲

```mermaid
sequenceDiagram
    autonumber
    participant UI as Web 控制台 / API 客户端
    participant GW as FastAPI 两段式 SSE 网关
    participant LG as LangGraph 主图与 Checkpointer
    participant Cache as AsyncCacheBackend 并发锁
    participant MCP as changeops-mcp + telemetry-mcp
    participant Store as 长期记忆存储 Memory Store

    UI->>GW: POST /api/v1/incidents/stream (X-API-Key, Idempotency-Key)
    Note over GW: 401 鉴权 -> 422 长度 -> 429 限流 -> 409/重放幂等
    GW->>LG: astream(initial_state, stream_mode=messages/updates/custom)
    LG-->>GW: progress / node_update (分诊 + Send 双隔离子图 + 规划 v1)
    GW-->>UI: SSE meta / keepalive / progress / node_update
    LG-->>GW: approval_gate 触发 interrupt(response_schema)
    GW-->>UI: SSE interrupt (thread_id, plan v1, editable_param_keys)
    Note over UI,GW: 第一段 SSE 优雅关闭，服务端零长连接挂起

    opt 页面刷新或跨端接管
        UI->>GW: GET /api/v1/incidents/{thread_id}
        GW->>LG: aget_state(thread_id)
        GW-->>UI: 200 公开快照 (state=awaiting_approval, pending_interrupt)
    end

    UI->>GW: POST /api/v1/incidents/{thread_id}/resume (approve / edit / reject)
    alt 非法载荷（缺驳回理由或参数越界）
        GW-->>UI: HTTP 422 GatewayErrorResponse（检查点零污染，可原地重填）
    else 合法批准或白名单编辑
        GW->>LG: astream(Command(resume=decision), thread_id)
        LG->>Cache: acquire_idempotency(opspilot:exec:key)
        LG->>MCP: execute_controlled_change (SQLite 持久账本防重)
        LG->>MCP: get_service_health (尾段实时复验健康翻转)
        LG->>Cache: complete_idempotency(receipt)
        alt resolved 且 verified_healthy == True
            LG->>Store: aput(("opspilot", "postmortems", service), incident_id)
        else aborted 或 escalated
            Note over LG,Store: 严禁写入长期记忆，防止污染后续语义回忆
        end
        GW-->>UI: SSE progress / node_update / done (含回执与复盘)
    end
```

### 四项核心工程机制对照

| 机制模块 | 核心实现锚点 | 生产不变量与边界保障 |
| :--- | :--- | :--- |
| **三态强校验审批门控** | `approval_gate` + `approval_decision_schema_for_action` | 节点内零外部副作用；非法恢复由原生 `interrupt(response_schema=...)` 与网关前置 `Depends` 双重拦截，绝不污染**检查点（Checkpointer）**；`replan_count >= 2` 自动熔断为 `aborted` |
| **双重幂等与健康复验** | `change_executor` + `AsyncCacheBackend` + `changeops-mcp` | 第一道缓存并发锁拦截瞬时并发（异常/取消时带 `idempotency:` 子命名空间精准释放）；第二道 SQLite 持久账本守住检查点重演；尾段 `telemetry-mcp` 实测健康未恢复 `healthy` 自动降级 `escalated` |
| **防污染记忆门控** | `postmortem_writer` + `_build_postmortem_narrative` | 全终态统一产出脱敏 `PostmortemReport`，但仅 `status == "resolved"` 且 `verified_healthy is True` 允许写入 `("opspilot", "postmortems", service)` |
| **两段式 SSE 与多端同源** | `create_opspilot_app` + `console.html` + `make_langgraph_dev_graph` | 首段 SSE 遇中断即优雅收束，原线程 `/resume` 续流；纯 ASGI `X-Request-ID` 零缓冲；单文件亮/暗控制台零前端构建；`langgraph.json` 复用同一主图工厂且不注入自定义持久化 |

---

## 3. 单一信源分步实现

### 3.1 纯审批零副作用节点 `approval_gate`

`approval_gate` 在调用 `interrupt()` 前绝不执行任何写操作，按当前计划的受控动作动态绑定细粒度校验模型（同时校验白名单键集合与整数/版本号取值边界）。收到 `reject` 且未达重规划上限时将驳回理由写回 `last_rejection_reason` 并路由回 `remediation_planner`；达上限则路由至 `postmortem_writer` 收口为 `aborted`：

<<< @/../capstone/src/opspilot/graph.py#hitl-approval-gate{python}[capstone/src/opspilot/graph.py]

### 3.2 双重幂等变更执行与尾段遥测复验

独立的 `change_executor` 节点先通过公共 `AsyncCacheBackend` 申请并发锁，再以工具调用协议触发本地 `stdio` `changeops-mcp`（由 SQLite `change_ledger` 主键守住跨进程/检查点重演幂等性），最后在同节点尾段调用只读 `telemetry-mcp` 实时核验服务健康翻转；任何异常或任务取消均通过带 `idempotency:` 前缀的 `delete` 清理占位锁：

<<< @/../capstone/src/opspilot/graph.py#idempotent-executor{python}[capstone/src/opspilot/graph.py]

### 3.3 全终态审计复盘与防污染长期记忆门控

`postmortem_writer` 承接 `resolved`、`aborted` 与 `escalated`（含只读升级与变更后健康复验未通过）四类结果，对 `root_cause`、`lessons_learned`、`timeline` 与记忆正文统一执行 `redact_text` 脱敏，并通过纵深防御条件守卫长期记忆写入口：

<<< @/../capstone/src/opspilot/graph.py#postmortem-memory-gate{python}[capstone/src/opspilot/graph.py]

### 3.4 Rich 流式审批终端（脚本化 + 非阻塞交互）

`opspilot-cli` 默认以 `--mode run` 运行完整闭环，借助 `on_event` 实时打印脱敏进度轨迹，并在 `--approval-mode interactive` 下通过 `asyncio.to_thread(builtins.input, ...)` 非阻塞采集审批决策，避免阻塞同事件循环内自举的本地 `telemetry-mcp` 服务：

<<< @/../capstone/src/opspilot/cli.py#opspilot-stream-cli{python}[capstone/src/opspilot/cli.py]

### 3.5 FastAPI 原生两段式 SSE 网关与生产弹性护栏

`create_opspilot_app` 通过纯 ASGI `_RequestIDMiddleware` 无缓冲贯穿 `X-Request-ID`，在异常处理器中统一 `redact_text` 脱敏，并在入口严格按照 `401 鉴权 -> 422 长度上限 -> 429 滑动窗口限流 -> 409/重放幂等防重` 顺序把关：

<<< @/../capstone/src/opspilot/gateway.py#opspilot-gateway-factory{python}[capstone/src/opspilot/gateway.py]

两段式 SSE 核心由 `_run_sse_segment` 统一驱动：`/api/v1/incidents/stream` 在主图抵达中断后推送结构化 `interrupt` 事件即优雅结束首段连接；`/api/v1/incidents/{thread_id}/resume` 在进入流式响应前通过前置依赖完成线程状态检查与动作级 `422` 强校验，再以原 `thread_id` 续流；`GET /api/v1/incidents/{thread_id}` 则提供页面刷新无损恢复能力：

<<< @/../capstone/src/opspilot/gateway.py#opspilot-two-phase-sse{python}[capstone/src/opspilot/gateway.py]

> 零前端构建的内嵌 Web 控制台随包封装于 `capstone/src/opspilot/console.html` 并由 `capstone/src/opspilot/console.py` 注入运行态配置交付至 `GET /`，遵循现代 Web `<meta name="color-scheme" content="light dark">` + `light-dark()` 双模切换、`:user-invalid` 无障碍表单校验与纯 `textContent` 防 XSS 渲染实践。

### 3.6 与生产网关同源的 `langgraph dev` 调试入口

为杜绝研发图与生产图分叉，`make_langgraph_dev_graph` 以异步上下文管理器复用同一 `build_opspilot_graph` 构建器，显式关闭自定义持久化（`attach_persistence=False`、`manage_persistence=False`）以便 `langgraph-cli[inmem]` 托管检查点与 Studio 断点调试，同时内部懒自举双传输本地 MCP 与 Milvus 语料库：

<<< @/../capstone/src/opspilot/graph.py#opspilot-langgraph-dev{python}[capstone/src/opspilot/graph.py]

对应的 `capstone/langgraph.json` 指向根 `uv` workspace 中的 `opspilot-capstone` 包：

<<< @/../capstone/langgraph.json{json}[capstone/langgraph.json]

---

## 4. 真实运行与双模视觉实证

### 4.1 Rich 流式审批终端真网全闭环实跑

执行 `uv run opspilot-cli --mode run --scenario standard-rollback`，以真实阿里云百炼（`qwen3.8-flash` + `qwen4-max` + `text-embedding-v4` + `gte-rerank-v2`）跑通从跨线程回忆、双隔离子图、中断审批放行、双重幂等回滚到长期记忆落盘的完整闭环：

<VpImage
  light="/images/capstone/hitl-cli-run-light.webp"
  dark="/images/capstone/hitl-cli-run-dark.webp"
  alt="OpsPilot 三态审批、双重幂等执行与防污染记忆闭环终端双模实跑截图"
  caption="真实百炼全闭环实跑：跨线程回忆 PM-PAY-2026-01 -> v1 审批批准 -> 真实执行 1 次 -> payment-gateway 从 critical 翻转至 healthy (P99=185ms) -> 回写 opspilot/postmortems/payment-gateway"
/>

重点剖析终端实跑中的四处关键实证：

1. **原线程中断恢复可观测轨迹**：流式进度在 `[ 75%] approval_gate` 停靠等待审批，受理 `[审批 #1] approve v1` 后由 LangGraph 检查点恢复进入 `[ 78%]` 与 `[ 85%] change_executor`，整条链路单调推进、状态可审计。
2. **双重幂等与健康状态真实翻转**：`03 双重幂等与复验` 显示 `真实执行次数=1 | deduplicated=False`，随后同节点尾段遥测探针确认 `payment-gateway` 从 `critical`（`v2.18.4`、`P99=1920ms`）真实翻转至 `healthy`（`v2.18.3`、`P99=185ms`）。
3. **防污染长期记忆成功沉淀**：因同时满足 `status == "resolved"` 且 `verified_healthy == True`，`04 复盘与记忆门控` 将脱敏后的故障经验写入 `opspilot/postmortems/payment-gateway`，后续线程即可直接语义召回。
4. **全链路自动脱敏保护**：控制台与报表全部输出均经 `redact_text` 与路径归一化处理，无任何密钥、认证 URI 或内网非回环地址泄露。

### 4.2 内嵌亮/暗双模 Web 控制台浏览器实态截屏

启动 `uv run opspilot-serve` 并发起真实首段 SSE 应急请求抵达审批中断后，访问 `http://127.0.0.1:8080/?thread_id=opspilot:INC-2026-0101` 经浏览器自动采集浅色与深色双模实态：

<VpImage
  light="/images/capstone/web-console-light.webp"
  dark="/images/capstone/web-console-dark.webp"
  alt="OpsPilot 内嵌单文件亮暗双模 Web 控制台审批门控实态浏览器截图"
  caption="真实百炼首段 SSE 停靠审批门控并经刷新恢复快照渲染：顶栏展示 /readyz 探活与亮/暗切换，左栏呈现双隔离子图实时证据与时间线，右栏展开三态受控审批表单"
/>

界面中的四项生产级细节一目了然：

1. **零构建双模原生主题**：顶栏实时展示运行模式、`/readyz` 探活状态（`sqlite / memory / MCP(6)`）与一键主题切换按钮，页面自动适配系统配色与文档站亮/暗模式。
2. **首段 SSE 优雅收束 + 刷新无损恢复**：URL 携带 `thread_id=opspilot:INC-2026-0101` 时页面自动调用 `GET /api/v1/incidents/{thread_id}` 从检查点还原遥测证据、Runbook 3 条引用、流式快照轨迹及 `awaiting_approval` 进度态。
3. **受控三态审批表单**：右栏直接呈现 `INC-2026-0101:v1` 幂等键、风险等级、候选动作与规划依据，支持 `approve`、`edit`（仅渲染当前动作允许的白名单参数输入框）与 `reject`（自动切换理由必填校验）。
4. **纯文本安全渲染与 Request-ID 追踪**：左上元信息条实时回显纯 ASGI 中间件贯穿的 `X-Request-ID`，所有流式事件与证据摘要均以安全文本节点挂载，规避 DOM XSS 风险。

---

## 5. 离线回归测试与生产避坑

### 离线测试接缝覆盖

本章全部行为由两套 100% 离线确定性端到端回归测试守卫（同时均附带锁定本地存储的 `@pytest.mark.live` 阿里云百炼冒烟用例）：

- **`capstone/tests/test_hitl_closed_loop.py`（9 项离线 + 1 项真网）**：在开启 `LANGGRAPH_STRICT_MSGPACK=true` 严格反序列化下验证批准与健康翻转、跨线程语义回忆、非法恢复不污染检查点、驳回重规划与编辑参数落地、`replan_count >= 2` 熔断零副作用、缓存与 SQLite 账本双层真路径去重、并发锁拦截与失败释放锁重试、复验未通过禁写记忆以及 CLI 交互式脱敏重填。
- **`capstone/tests/test_serving_gateway.py`（6 项离线 + 1 项真网）**：通过 `httpx.ASGITransport` 直接驱动 FastAPI ASGI 生命周期，验证 `capstone/langgraph.json` 官方校验与 `make_langgraph_dev_graph` 实例化、`/healthz` 与降级 503 脱敏 `/readyz`、`GET /` 双模控制台与 `/api/v1/scenarios`、`401/422/429/409/500` 边界防线以及两段式 SSE 完整中断续流与刷新恢复。

```bash
# 运行第 3 章全部离线确定性回归测试（零外网依赖）
uv run pytest capstone/tests/test_hitl_closed_loop.py capstone/tests/test_serving_gateway.py -v

# 按需显式执行阿里云百炼真网全闭环与两段式 SSE 网关冒烟
uv run pytest capstone/tests/test_hitl_closed_loop.py capstone/tests/test_serving_gateway.py -m live -v
```

### 高频生产避坑清单

1. **释放幂等锁必须显式附带 `idempotency:` 子命名空间**：公共 `AsyncCacheBackend.acquire_idempotency(key)` 内部将键写入 `<prefix>idempotency:<key>`，而 `delete()` 不会自动补前缀；异常或任务取消释放锁时必须调用 `await cache_backend.delete(f"idempotency:{lock_key}")` 并捕获清理异常，否则失败后会残留 `in_progress` 锁直至 TTL 过期。
2. **SSE 续流接口必须在发出响应头前完成 `422` 校验**：FastAPI `EventSourceResponse` 一旦进入异步生成器产出首帧，HTTP 状态码即固定为 `200 text/event-stream`。将线程存在性（`404`）、中断态检查（`409`）与动作级 `ApprovalDecision` 强校验（`422`）全部前置至 `Depends(_prepare_resume_guard)`，才能在返回标准 HTTP `422` 的同时保证检查点零污染。
3. **切勿使用 Starlette `BaseHTTPMiddleware` 包裹 SSE 路由**：`BaseHTTPMiddleware` 容易对流式响应引入额外缓冲或取消传播问题；贯穿 `X-Request-ID` 必须采用纯 ASGI 中间件拦截 `http.response.start` 消息。
4. **`langgraph dev` 导出工厂严禁绑定自定义 Checkpointer 或 Store**：`langgraph-cli[inmem]` 会在运行时自动注入平台托管的检查点与记忆存储，若导出图自带实例会触发本地启动拦截；图内节点通过 `store: BaseStore | None = None` 优先消费注入实例、缺省回退至 `runtime.store` 即可两套运行态无缝兼容。

---

## 6. 动手挑战任务

1. **增加高危动作二次确认与审批超时告警**：在 `gateway.py` 的 `GET /api/v1/incidents/{thread_id}` 快照中计算当前中断等待时长（秒），并在 `console.html` 中为 `risk_level == "high"` 且等待超时的方案增加醒目提醒徽章，补充对应 ASGI 离线单测。
2. **扩展 Web 控制台的请求级幂等重试按钮**：在 `console.html` 发起 `/api/v1/incidents/stream` 与 `/resume` 时自动生成并携带 `Idempotency-Key` 请求头，验证网络闪断后使用同一键重放能直接收到 `X-Idempotent-Replay: true` 的历史 SSE 帧而不重复触发模型调用。
3. **接入外部 Redis 8 与 PostgreSQL 验证双模无缝切换**：按 [环境配置契约](/reference/env-contract) 配置 `POSTGRES_URI` 与 `REDIS_URL` 后重启 `opspilot-serve`，确认浏览器刷新跨进程重启仍能通过 `GET /api/v1/incidents/{thread_id}` 无损恢复审批卡片并由真实 Redis 8 承接限流与幂等锁。
