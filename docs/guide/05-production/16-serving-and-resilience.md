---
title: Lab 16 · FastAPI 原生 SSE 流式网关与 Redis 8 弹性护栏
sidebarTitle: Lab 16 · SSE 网关与弹性护栏
order: 16
description: 结合 langgraph.json / langgraph dev 研发热重载入口与 FastAPI 0.168+ 原生 fastapi.sse 流式网关，集成公共 Redis 8 双模缓存、原子 Lua 滑动窗口限流、Idempotency-Key 幂等防重与边界安全加固。
---

# Lab 16 · FastAPI 原生 SSE 流式网关与 Redis 8 弹性护栏

## 1. 业务场景与交付目标

完成了链路观测（[Lab 14](/guide/05-production/14-observability-tracing)）与四维回归评测（[Lab 15](/guide/05-production/15-agent-evaluation)）后，把 Agent 从本地脚本推向高并发线上服务还缺最后一道工程防线：本地 `invoke()` / `stream()` 既缺少面向前端的标准 HTTP/SSE 协议与研发热重载调试体验，也抵挡不住重复刷屏、突发流量洪峰、网络抖动重试、超长恶意输入以及未脱敏异常堆栈泄露。

本**实验单元（Lab）**（`labs/lab-16-serving-and-resilience`）以**“云原生服务排障助手”高并发流式微服务 API**为微场景，在同一份 LangGraph 多模式异步核心图之上落地双入口服务化方案：

- **研发期标准入口**：提供兼容 `uv` 工作区的 `langgraph.json`，支持 `langgraph dev` 本地热重载调试，并在默认离线单测中持续以 `langgraph_cli.config.validate_config_file` 校验合法性。
- **生产期原生 SSE 网关**：直接使用 FastAPI `0.168+` 内置 `fastapi.sse.EventSourceResponse`（零第三方 SSE 扩展），同时暴露 `POST /v1/agent/stream`（流式 SSE）、`POST /v1/agent/invoke`（同步 JSON）、`GET /healthz`（存活）与 `GET /readyz`（就绪）。
- **Redis 8 弹性护栏与边界加固**：接入公共 `open_async_cache_backend` 实现规范化 TTL 响应缓存（`X-Cache: HIT/MISS` + `bypass_cache`）、租户级原子 Lua 滑动窗口限流（`429` + `Retry-After`）、`Idempotency-Key` 并发防重（`409` / 完成态重放），叠加租户 `X-API-Key` 鉴权（`401`）、输入长度上限（`422`）、单次推理超时熔断、全局 `redact_text` 异常脱敏与纯 ASGI 无缓冲 `X-Request-ID` 贯穿。

> 依赖隔离：`fastapi`、`uvicorn`、`langgraph-cli[inmem]` 与 `httpx` 仅声明在 `labs/lab-16-serving-and-resilience/pyproject.toml`，不污染公共底座包依赖面。

### 一键运行命令

```bash
# 1. 同步工作区并校验脱敏环境状态（空 REDIS_URL 自动回退内存，已配则直连外部 Redis 8）
uv sync --all-packages
uv run lc-doctor

# 2. 自包含起停本地随机端口 Uvicorn，一键实跑 7 步生产护栏验收（支持 --offline 零外网运行）
uv run lab-16-demo --tier fast

# 3. 常驻启动生产网关并访问 http://127.0.0.1:8016/docs 交互调试
uv run lab-16-serve --host 127.0.0.1 --port 8016

# 4. 使用 langgraph dev 热重载调试同一核心图（在仓库根目录执行）
uv run --package lab-16-serving-and-resilience langgraph dev --config labs/lab-16-serving-and-resilience/langgraph.json
```

---

## 2. 核心架构图与机制精讲

<VpImage
  light="/images/lab-16/serving-resilience-arch-light.webp"
  dark="/images/lab-16/serving-resilience-arch-dark.webp"
  alt="Lab 16 FastAPI 原生 SSE 网关与 Redis 8 弹性服务化四层架构图"
  caption="Lab 16 四层服务化架构：边界防护 -> 双入口网关 -> LangGraph 多模式异步流 -> 双模基础设施"
/>

### 双入口定位与弹性边界速查

| 层级 / 机制 | 关键接口或响应头 | 工程语义与失败契约 |
| :--- | :--- | :--- |
| **研发入口** | `langgraph.json` + `langgraph dev` | 托管持久化（图工厂传 `checkpointer=None`），对齐 LangGraph Platform 协议，适合本地断点与图谱热重载 |
| **生产流式入口** | `POST /v1/agent/stream`（`fastapi.sse`） | 将 `custom` / `messages` / `updates` 桥接为 `meta` / `: keepalive` / `progress` / `token` / `done` / 脱敏 `error` 帧 |
| **租户鉴权与输入校验** | `X-API-Key` / `max_query_chars` | 先鉴权（缺省或非法返回 `401`），再校验正文长度（超限返回 `422`），避免非法请求白白消耗租户限流配额 |
| **滑动窗口限流** | `X-RateLimit-Limit` / `Remaining` / `Retry-After` | 外部 Redis 8 走单条原子 Lua `EVAL + ZSET` 脚本无竞态计数，超限立即返回 `429`；无 Redis 时自动回退内存滑窗 |
| **规范化缓存** | `X-Cache: HIT / MISS`、`bypass_cache` | 对 `(tenant_id, lower(service), normalize(query))` 求 SHA-256 哈希缓存，支持显式强制回源 |
| **幂等防重** | `Idempotency-Key` / `X-Idempotent-Replay` | Redis `SET NX EX` 占位；并发进行中返回 `409 Conflict`，执行完成后直接回放落盘载荷；异常或超时立即释放锁 |
| **探活与追踪** | `/healthz`、`/readyz`、`X-Request-ID` | 纯 ASGI 中间件无缓冲贯穿 `X-Request-ID`；`/readyz` 实探缓存限流后端，不可用返回脱敏 `503` |

---

## 3. 单一信源分步实现

### 3.1 共享核心图与 `langgraph.json` 声明

核心状态机在同步路径与原生异步路径之间通过 `RunnableLambda(..., afunc=...)` 保持对称，在 `astream(..., stream_mode=["messages", "updates", "custom"])` 下同时向网关输送阶段进度、工具更新与逐 Token 增量；`make_langgraph_dev_graph` 不接管外部**检查点（Checkpointer）**，供 `langgraph dev` 自动挂载托管持久化。

<<< @/../labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/graph.py#lab16-serving-graph{python}[labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/graph.py]

在 `langgraph-cli 0.5+` 中可直接声明 `source.kind = "uv"` 对齐仓库根 `uv` 工作区，避免重复维护两份依赖清单：

<<< @/../labs/lab-16-serving-and-resilience/langgraph.json{json}[labs/lab-16-serving-and-resilience/langgraph.json]

### 3.2 应用工厂与共享底座生命周期管理

`create_agent_app(...)` 通过 FastAPI `lifespan` + `AsyncExitStack` 闭环托管三大共享资源——`open_async_cache_backend`（Redis 8 / 内存）、`open_async_checkpointer`（PostgreSQL / SQLite）与 `open_observability`（双隔离**观测上下文（Observability Context）**），同时保留显式依赖注入参数供离线 ASGI 测试零外网替换：

<<< @/../labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/app.py#lab16-app-factory{python}[labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/app.py]

### 3.3 全局脱敏与三道入口护栏依赖

全局兜底异常处理器统一经 `redact_text` 清洗异常文本，彻底阻断带密码连接串与非回环 IP 外泄；`_guard_tenant_request` 作为共享 `Depends(...)` 挂在同步与流式两条路由之前，严格按 `401 鉴权 → 422 长度校验 → 429 滑动窗口限流` 顺序拦截：

<<< @/../labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/app.py#lab16-security-resilience{python}[labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/app.py]

### 3.4 FastAPI 原生 SSE 流式桥接与超时熔断

FastAPI `0.168+` 内置 `EventSourceResponse` 会在进入异步生成器前先发送 HTTP 响应头，因此我们通过 `_resolve_stream_cache` 依赖在生成器启动前预查规范化缓存并写入 `X-Cache`，随后在 `asyncio.timeout(...)` 熔断护栏内逐帧 `yield ServerSentEvent(...)` 与 `: keepalive` 保活注释：

<<< @/../labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/app.py#lab16-sse-endpoint{python}[labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/app.py]

### 3.5 同步 JSON 端点：幂等防重与规范化缓存

`POST /v1/agent/invoke` 串联 `Idempotency-Key` 并发占位（进行中 `409` / 完成态重放 `X-Idempotent-Replay: true`）、空白与大小写归一化缓存（`X-Cache: HIT/MISS` + `bypass_cache` 强制回源）以及超时/异常时的幂等锁主动释放，防止客户端重发永久卡死：

<<< @/../labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/app.py#lab16-invoke-endpoint{python}[labs/lab-16-serving-and-resilience/src/lab_16_serving_and_resilience/app.py]

---

## 4. 真实运行与双模视觉实证

### 4.1 FastAPI OpenAPI 交互式接口契约（`/docs`）

启动 `uv run lab-16-serve` 后，FastAPI 自动生成覆盖健康探针与 Agent 网关全部端点的 OpenAPI 3.1 契约文档（经 `capture.py` 自动采集亮/暗双模 2x 无损 WebP）：

<VpImage
  light="/images/lab-16/openapi-docs-light.webp"
  dark="/images/lab-16/openapi-docs-dark.webp"
  alt="Lab 16 FastAPI OpenAPI /docs 亮暗双模接口文档截图"
  caption="FastAPI 自动生成的 /docs 交互契约（涵盖 /healthz、/readyz、/v1/agent/invoke 与 /v1/agent/stream）"
/>

### 4.2 阿里云百炼 + 外部 Redis 8 端到端 7 步实跑实证

以下截图由 `uv run lab-16-demo --tier fast` 在真实阿里云百炼（`qwen3.8-flash`）与外部 Redis 8 实例上通过本地 Uvicorn 真实 HTTP/SSE 回路实跑并经脱敏流水线采集：

<VpImage
  light="/images/lab-16/gateway-demo-light.webp"
  dark="/images/lab-16/gateway-demo-dark.webp"
  alt="Lab 16 阿里云百炼与 Redis 8 七步生产护栏实跑双模报表"
  caption="真实百炼 qwen3.8-flash + Redis 8 实跑：原生 SSE 62 帧流式输出、规范化缓存约 9x 加速、幂等重放、429 限流与 401 鉴权"
/>

逐项拆解本次真实观测指标：

1. **探活与后端确认（步骤 1）**：`/healthz` 与 `/readyz` 在 `81.7ms` 内双双返回 `200`，实证已直连外部 `redis`（`REDIS_URL` 留空时自动切换为 `memory`）。
2. **原生 SSE 流式桥接（步骤 2）**：针对 `order-gateway` 排障请求，网关连续吐出 `meta=1`、`progress=5`、`token=62`、`done=1` 与 `: keepalive` 保活帧，完整拼装出基于 `inspect_k8s_pod_health`、`query_gateway_latency` 与 `RB-EDGE-01` Runbook 的根因与止血结论。
3. **幂等重放与规范化缓存加速（步骤 3 → 5）**：首次 `search-edge` 推理耗时 `4420.8ms`（`X-Cache=MISS`）；携带相同 `Idempotency-Key` 的重发直接零模型调用回放（`Replay=true`）；随后将服务名改为大写 `SEARCH-EDGE` 并插入多余空格的同类请求依然命中规范化缓存（`X-Cache=HIT`，耗时降至 `486.6ms`，约 `9x` 加速，彻底省去模型 Token 账单）。
4. **租户限流与边界鉴权（步骤 6 → 7）**：单租户滑窗配额 `4 req / 30s` 耗尽后，第 5 次请求被 Redis 原子 Lua 脚本直接拦截为 `429` 并附 `Retry-After=19s`；非法 `X-API-Key` 在 `6.4ms` 内被拒为 `401` 且响应头仍完整携带 `X-Request-ID` 供安全审计检索。

### 4.3 生产部署演进路径（自托管容器 ↔ LangGraph Cloud）

当本地原型通过本实验单元验收后，可按团队基建现状选择两条平滑演进路线：

- **自托管容器化（推荐国内可控落地）**：将 `lab-16-serve` 打包为多阶段 `uv` 精简镜像，在 Kubernetes 中以多副本 Uvicorn/Gunicorn 部署，配置 Liveness（`/healthz`）与 Readiness（`/readyz`）探针，挂载外部 **PostgreSQL + pgvector**（检查点与长期记忆）、**Redis 8**（跨副本共享缓存/限流/幂等）及自托管 **Arize Phoenix / Langfuse v5**，前置 Nginx / Envoy 关闭代理缓冲（`X-Accel-Buffering: no`）以保证 SSE 逐帧零延迟下发。
- **托管平台延伸（可选）**：同一份 `langgraph.json` 可直接对接 **LangGraph Cloud / LangSmith Studio** 获取开箱即用的线程队列、Cron 调度与可视化调试面板，无需改写核心状态机代码。

---

## 5. 离线回归测试与生产避坑

### 离线确定性测试策略

默认测试套件（`labs/lab-16-serving-and-resilience/tests/test_serving_and_resilience.py`）通过 `httpx.AsyncClient(transport=ASGITransport(app=app))` 直接在进程内驱动完整 ASGI 应用，结合**离线测试替身（Offline Test Double）**（`ScriptedToolChatModel` + 可控延迟子类）与 `open_async_cache_backend` 内存后端，实现零外网、零费用、100% 确定性回归：

```bash
# 运行 Lab 16 全部 8 项离线确定性 ASGI / SSE / langgraph.json 断言
uv run pytest labs/lab-16-serving-and-resilience -v

# 按需运行真实阿里云百炼 + 外部 Redis 8 联动冒烟（自动清理本次临时前缀键）
LIVE_TEST_ENABLE_STORAGE=true uv run pytest -m live labs/lab-16-serving-and-resilience -v
```

### 高频生产避坑清单

1. **勿用 `BaseHTTPMiddleware` 包裹原生 SSE 网关**：Starlette 的 `BaseHTTPMiddleware` 会拦截响应体构建流包装器，极易引发 SSE 首字节缓冲或客户端断连取消异常；改用纯 ASGI 中间件（`_RequestIDMiddleware`）可无缓冲贯穿 `X-Request-ID`。
2. **SSE 响应头必须在进入异步生成器前设置**：FastAPI `EventSourceResponse` 在首个 `yield` 前就已向客户端发送 `http.response.start`，在生成器内部再修改 `response.headers["X-Cache"]` 不会生效；须将缓存预查前移至 `Depends(...)` 依赖中完成。
3. **幂等锁异常必须主动释放**：若首个携带 `Idempotency-Key` 的请求在模型推理阶段超时或抛出异常，必须立即 `delete("idempotency:<key>")` 释放 `in_progress` 占位，否则客户端重试将在整段锁 TTL 内被误拒为 `409 Conflict`。
4. **共享 Redis 严禁调用高危全局命令**：线上共享 Redis 8 实例普遍通过 `rename-command` 禁用 `FLUSHALL`、`FLUSHDB` 与 `CONFIG`；所有业务键、限流桶与测试临时键一律通过 `resolve_redis_key` 强制前缀隔离并在清理时逐键 `DELETE`。
5. **Windows 下对接外部异步 PostgreSQL 的事件循环**：`psycopg` 异步驱动不兼容 Windows 默认 `ProactorEventLoop`；`lab-16-serve` 与 `lab-16-demo` 启动前已显式切换 `SelectorEventLoop`，在容器 Linux 环境下天然兼容 `uvloop` / 默认事件循环。

---

## 6. 动手挑战任务

1. **按成本档位分级限流与配额**：扩展 `_guard_tenant_request`，为 `smart` 高能力模型推理配置更严格的令牌桶权重（例如 1 次 `smart` 推理消耗 3 个配额单位），并在响应头补充 `X-Model-Tier`，编写离线 ASGI 单测验证同租户调用 `fast` 与 `smart` 的配额扣减差异。
2. **SSE 断线重连与 `Last-Event-ID` 续传**：结合 FastAPI `ServerSentEvent(retry=3000)` 与 Redis 列表缓存最近 50 帧事件，当客户端重连携带 `Last-Event-ID` 时从断点续发未消费事件帧，并用 `httpx.AsyncClient` 模拟断线重连验收无重复、无漏帧。
3. **语义级熔断降级**：当外部 Redis 8 短时抖动导致 `check_rate_limit` 抛出连接异常时，为 `create_agent_app` 增加可配置的 `fail_open_on_cache_error: bool = False` 策略开关（默认 Fail-Closed 保护模型预算，显式开启后可降级放行并在响应头标记 `X-Resilience-Mode: degraded`），同时保持 `/readyz` 准确返回 `503`。
