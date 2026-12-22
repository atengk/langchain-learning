# 0004：双隔离可观测上下文与 Redis 8 双模缓存限流工厂契约

status: accepted

在 [ADR-0001](./0001-model-storage-factory-and-fallback-contract.md) 与 [ADR-0002](./0002-checkpointer-and-store-isolation-contract.md) 确立**存储工厂（Storage Factory）**上下文管理、脱敏 Fail-Fast 与前缀隔离契约的基础上，我们在 `packages/shared` 中新增**观测上下文（Observability Context）**（`open_observability`，对接 Arize Phoenix 与 Langfuse）以及 Redis 8 双模缓存限流工厂（`open_cache_backend` / `open_async_cache_backend`）。我们决定：为 OpenInference（Phoenix）与 Langfuse v5 分别维护彼此独立的隔离 `TracerProvider` 并在退出上下文时统一冲刷与清理实例缓存；OTLP 采集默认采用 HTTP/Protobuf（`/v1/traces`）而不强依赖 gRPC 扩展；Redis 8 工厂聚焦键值缓存、滑动窗口限流与幂等锁三类生产弹性原语，不引入 `langgraph-checkpoint-redis`。

## Considered Options

- **双隔离 `TracerProvider` + 退出清理缓存 vs 共享全局 `TracerProvider`**：`openinference-instrumentation-langchain` 与 `langfuse 5.x` 底层均基于 `opentelemetry-sdk>=1.45`。若两者共享同一全局 `TracerProvider`，既会导致同一条 LangChain 调用同时触发 OpenInference 与 `CallbackHandler` 造成跨后端重复上报，又会污染同进程内相邻单元测试；同时实测 `langfuse 5.3.0` 会在 `LangfuseResourceManager` 中按 `public_key` 缓存已关闭实例，若二次上下文复用同 `public_key` 会静默丢失全部 Span。改为在 `open_observability` 中为两个后端分配独立 `TracerProvider`（均支持零外网挂载 `InMemorySpanExporter` 离线断言），双后端分别挂载基于 `redact_text` 的敏感属性脱敏，退出时统一执行 `force_flush()`、`shutdown()`、卸载 `LangChainInstrumentor` 并清理 `LangfuseResourceManager` 实例缓存。
- **OTLP HTTP/Protobuf（`/v1/traces`）默认直连 vs OTLP gRPC（`4317`）+ `arize-phoenix-otel`**：直接基于轻量的 `opentelemetry-sdk` + `opentelemetry-exporter-otlp-proto-http` + `openinference-instrumentation-langchain` 推送至 Phoenix `6006/v1/traces`，避免引入 `grpcio` 原生二进制扩展并天然绕过 Windows 本机代理对 HTTP/2 gRPC 的兼容痛点；当**环境配置契约（Env Contract）**仅配置基础地址（如 `http://host:6006`）时自动补齐 `/v1/traces`，误填 `:4317` 时直接抛出指向 HTTP 端点的清晰诊断异常。
- **Redis 8 聚焦缓存/限流/幂等原语 vs 引入 `langgraph-checkpoint-redis`**：[ADR-0002](./0002-checkpointer-and-store-isolation-contract.md) 已将**检查点（Checkpointer）**与**长期记忆存储（Memory Store）**稳定落在 SQLite ↔ PostgreSQL 双模体系；引入 `langgraph-checkpoint-redis` 会额外耦合 RediSearch 索引生命周期而无助于第 5 篇服务化与第 6 篇 `OpsPilot` 的主线目标。改为直接基于 `redis>=8.0.0`（配进程内对等 `InMemoryCacheBackend`）实现键值 JSON 缓存、原子 Lua `EVAL` + `ZSET` 滑动窗口限流与 `SET NX EX` 幂等锁，全部键强制经 `resolve_redis_key` 拼接 `REDIS_KEY_PREFIX`，严禁调用任何 `FLUSHALL`、`FLUSHDB` 或 `CONFIG` 命令。

## Consequences

- `redis>=8.0.0`、`opentelemetry-sdk>=1.45.0`、`opentelemetry-exporter-otlp-proto-http>=1.45.0`、`openinference-instrumentation-langchain>=0.1.90` 与 `langfuse>=5.0.0` 作为 `packages/shared` 直接依赖，供第 5 篇（Lab 14、Lab 16）与第 6 篇（`OpsPilot` **综合实战（Capstone）**）统一复用；评测库（`agentevals`、`openevals`）与服务化框架（`fastapi`、`uvicorn`、`langgraph-cli[inmem]`）分别隔离在对应**实验单元（Lab）**包内。
- 当 `PHOENIX_COLLECTOR_ENDPOINT` 与 `LANGFUSE_*` 均未配置时，`open_observability` 保持零外发静默状态；涉及**人工介入（Human-in-the-Loop）**中断恢复时，调用方通过 `ObservabilitySession.build_langchain_config(thread_id=...)` 基于确定性 `trace_id` 将多轮分离执行串联为单条完整 Langfuse Trace。
- 当 `STORAGE_BACKEND_MODE=auto` 且 `REDIS_URL` 非空时，`open_cache_backend` / `open_async_cache_backend` 建连即执行 `PING` 探活，失败立即经 `redact_text` 脱敏抛出 `StorageConnectionError` Fail-Fast；面向外部 Redis / Phoenix / Langfuse 的 `@pytest.mark.live` 集成测试默认安全跳过，需显式开启 `LIVE_TEST_ENABLE_STORAGE=true`（Redis）或对应观测环境变量后才执行。
