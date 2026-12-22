---
title: 环境配置契约（Env Contract）
order: 1
description: 全仓 .env.example 环境变量分组契约、阿里云百炼与 OpenAI 兼容切换说明，以及中间件本地零门槛回退与 Fail-Fast 规则。
---

# 环境配置契约（Env Contract）

本仓库通过根目录 `.env.example` 统一声明模型与外部中间件的接入契约，确保**个人凭据与私有基础设施地址严格隔离在本地 `.env` 中**（绝不入库），同时让任意读者均可零 Docker 跑通全套核心实验。

## 五大配置区块总览

| 配置区块 | 核心变量 | 默认行为 |
| :--- | :--- | :--- |
| **1. 模型与推理** | `DASHSCOPE_API_KEY`、`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_FAST_MODEL`、`LLM_SMART_MODEL`、`LLM_VENDOR_HINT` | 默认对接阿里云百炼兼容协议（`qwen3.8-flash` / `qwen4-max`），按 `LLM_VENDOR_HINT` 隔离厂商专有参数 |
| **2. 向量与重排** | `EMBEDDING_MODEL`、`EMBEDDING_DIMENSIONS`、`EMBEDDING_CHUNK_SIZE`、`RERANK_PROVIDER`、`RERANK_MODEL` | 默认 `text-embedding-v4`（1024 维、单批 10 条）与 `gte-rerank-v2`；`RERANK_PROVIDER=auto` 且无密钥时优雅降级为本地词法重排 |
| **3. 存储与中间件** | `STORAGE_BACKEND_MODE`、`POSTGRES_URI`、`MILVUS_URI`、`MILVUS_TOKEN`、`REDIS_URL` | `auto` 模式下变量留空自动回退 SQLite / Milvus Lite / 进程内内存缓存与限流；已填 URI 但连接失败立即 **Fail-Fast** |
| **4. 可观测性** | `LANGSMITH_TRACING`、`PHOENIX_COLLECTOR_ENDPOINT`、`LANGFUSE_BASE_URL` | 默认全部关闭，零静默外泄；Phoenix 采用 OTLP HTTP（示例 `http://127.0.0.1:6006/v1/traces`，禁用 `:4317` gRPC），Langfuse 面向自托管服务端 v3+ 对接 Python SDK v5 |
| **5. 测试与安全脱敏** | `LIVE_TEST_ENABLE_STORAGE`、`REDACT_EXTRA_SECRETS` | 默认隔离外部存储集成测试，并在日志与终端截图渲染前屏蔽所有敏感值 |

## 双模存储切换规则

1. **留空即本地闭环**：不填写 `POSTGRES_URI`、`MILVUS_URI` 与 `REDIS_URL` 时，**存储工厂（Storage Factory）**自动在 `.local-data/` 目录下创建 SQLite（含 `sqlite-vec`）与 Milvus Lite 数据库，并使用进程内内存缓存与限流（`REDIS_URL` 仅用于缓存、滑动窗口限流与幂等锁，不承载**检查点（Checkpointer）**）。
2. **显式配置即 Fail-Fast**：在 `STORAGE_BACKEND_MODE=auto` 下，只要配置了外部连接串却无法连通或认证失败，工厂会直接抛出脱敏后的 `StorageConnectionError`，严禁静默降级到本地制造“假绿灯”。
3. **一键临时强制本地**：在保留 `.env` 中外部地址不动的前提下，临时传入 `STORAGE_BACKEND_MODE=local` 即可一键切回纯本地离线运行。
4. **双隔离观测与 OTLP HTTP 约定**：**观测上下文（Observability Context）**在 `PHOENIX_COLLECTOR_ENDPOINT` 与 `LANGFUSE_*` 全空时零外发静默；配置基础 Phoenix 地址（如 `http://127.0.0.1:6006`）时自动补齐 `/v1/traces`，误填 `:4317` 会直接报错引导修正；执行 `uv run lc-doctor` 可查看脱敏后的 `phoenix_observability` 与 `langfuse_observability` 状态位。

如需在本机快速拉起参考中间件容器演练生产切换，可执行：

```bash
docker compose -f deploy/docker-compose.yml up -d
```
