---
title: 04 · 跨中断追踪、四维评测 CI 门禁与双模切换交付
sidebarTitle: 04 · 观测评测与生产交付
order: 4
description: 打通 OpsPilot 跨人工介入中断的双隔离观测上下文串联（Arize Phoenix OpenInference 与 Langfuse v5）、6 用例四维自动化评测与 CI 退出码门禁（opspilot-eval），以及本地零依赖与外部 PostgreSQL / Milvus / Redis 8 的生产双模切换交付清单。
---

# 04 · 跨中断追踪、四维评测 CI 门禁与双模切换交付

## 1. 业务场景与交付目标

完成多端服务化交付（[03 · 三态人工审批、双重幂等与两段式 SSE 服务化](/guide/06-capstone/03-hitl-streaming-serving)）后，一台真正敢于上线承接核心研发故障应急的智能体平台，还必须过好最后三道“可观测、可度量、可部署”的交付关：

1. **跨中断链路断裂与凭据泄露风险**：人工审批将一次故障处置拆成首段排查与恢复执行两轮异步请求；若缺乏确定性 `trace_id` 归并，链路会在审批边界碎成两条孤立轨迹；若未对 Span 属性与事件实施强制脱敏，告警文本里的数据库连接串、令牌或内网 IP 还会直接外泄到追踪后端。
2. **模型与提示词迭代缺乏客观退化防线**：只看单次手工运行很容易漏掉重规划退化、低置信误触发变更、越权参数注入或防污染记忆破坏；必须用可重复执行的自动化基准评测与退出码门禁把回归拦截在合入主干之前。
3. **开发机零依赖与生产外部中间件切换割裂**：团队既希望新成员零 Docker 一键跑通全套**综合实战（Capstone）**，又要求上线时无需修改一行应用源码就能无缝切到独立 PostgreSQL、Milvus Standalone 与 Redis 8，并在外部中间件故障时立即 Fail-Fast 而非制造静默降级假象。

本章作为 `OpsPilot` 收官篇，完整交付上述三项生产收口能力：

- **跨中断双隔离观测串联**：在 `OpsPilotRuntime`、Rich CLI 与 FastAPI 两段式 SSE 网关全链路接入公共**观测上下文（Observability Context）**（`open_observability`），初始段与恢复段通过 `Langfuse.create_trace_id(seed=thread_id)` 归并至同一 32 位十六进制 `trace_id`，同时采集脱敏后的 Arize Phoenix（OpenInference）Span 树并自动归因最慢节点，全空环境默认静默零外发。
- **六用例四维评测与 CI 门禁**：内置 6 类典型运维场景强类型 JSONL 基准评测集，提供 `opspilot-eval` CLI，一次执行**执行轨迹（Trajectory）**四模式匹配（`agentevals`）、零随机确定性安全断言、固定高能力档位（`smart`）结构化 Rubric **评测裁判（LLM-as-a-Judge）**以及延迟/Token 性能汇总，低于 `--min-pass-rate`（默认 `0.85`）自动返回退出码 `1` 阻断 CI。
- **双模存储无缝切换与交付校验**：围绕公共**存储工厂（Storage Factory）**落地本地 SQLite / Milvus Lite / 进程内缓存与外部 PostgreSQL / Milvus Standalone / Redis 8 的前缀隔离、脱敏 Fail-Fast 与 `STORAGE_BACKEND_MODE=local` 一键回退交付清单。

### 一键运行命令

```bash
# 1. 运行真实阿里云百炼全闭环，并打印跨中断双隔离观测串联与慢节点 TOP 5 审计表
uv run opspilot-cli --mode run --scenario standard-rollback --trace-report

# 2. 运行 6 用例真实百炼 + smart 裁判四维评测与 CI 门禁（默认阈值 >= 0.85）
uv run opspilot-eval --min-pass-rate 0.85

# 3. 零外网离线运行四维评测并导出脱敏 JSON 报告（适用于 CI 快速门禁）
uv run opspilot-eval --offline --min-pass-rate 0.85 --json-out .local-data/eval-report.json

# 4. 可选：拉起本地参考外部中间件演练双模无缝切换（附 --profile milvus 可一并启 Milvus Standalone）
docker compose -f deploy/docker-compose.yml up -d
docker compose -f deploy/docker-compose.yml --profile milvus up -d

# 5. 保留 .env 外部中间件 URI 不动，临时一键切回纯本地零依赖运行
STORAGE_BACKEND_MODE=local uv run opspilot-cli --mode probe
```

---

## 2. 核心架构图与机制精讲

```mermaid
flowchart LR
    Entry["CLI / FastAPI 两段式 SSE"] -->|thread_id 统一注入| Obs["双隔离观测上下文 (Observability Context)"]
    Obs -->|独立 Provider + 脱敏| Phoenix["Arize Phoenix (OpenInference OTLP HTTP)"]
    Obs -->|确定性 32 位 trace_id| Langfuse["Langfuse v5 (单 Trace 跨中断归并)"]

    Bench["6 用例 JSONL 基准集"] --> Eval["opspilot-eval 四维评测引擎"]
    Eval --> D1["1. agentevals 轨迹匹配"]
    Eval --> D2["2. 确定性终态与安全红线"]
    Eval --> D3["3. smart 档位评测裁判"]
    Eval --> D4["4. 延迟 P95 与 Token 汇总"]
    D1 & D2 & D3 & D4 --> Gate{"通过率 >= 0.85?"}
    Gate -->|否 exit 1| Block["阻断 CI 合入"]
    Gate -->|是 exit 0| Ship["双模存储工厂生产交付"]
```

### 三大交付支柱设计对照

| 交付支柱 | 核心实现锚点 | 生产不变量与边界保障 |
| :--- | :--- | :--- |
| **跨中断双隔离观测** | `build_opspilot_run_config` + `summarize_captured_traces` + `open_observability` | OpenInference 与 Langfuse v5 分别独占独立 `TracerProvider` 杜绝重复上报；初始段与 `/resume` 恢复段以 `seed=thread_id` 生成相同 32 位十六进制 `trace_id`；双侧 Span 属性与事件在导出前强制 `redact_text`；全空环境静默零外发 |
| **四维自动化评测门禁** | `opspilot_benchmark.jsonl` + `evaluate_opspilot_*` + `run_opspilot_eval_suite` | 覆盖回滚、驳回重规划编辑、熔断中止、跨线程回忆、低置信升级与越权注入 6 大场景；轨迹匹配、确定性红线、固定 `smart` 裁判评分卡三者同时达标才计为用例通过；低于 `--min-pass-rate` 返回非零退出码 `1` |
| **双模存储与 Fail-Fast** | `Storage Factory` + `STORAGE_BACKEND_MODE` + `deploy/docker-compose.yml` | 外部 URI 全空自动回退 SQLite / Milvus Lite / 内存缓存；显式配置外部地址但不可达时立即抛出脱敏 `StorageConnectionError` 杜绝假绿灯；临时纯本地演练通过 `STORAGE_BACKEND_MODE=local` 无损切换，绝不污染共享实例 |

---

## 3. 单一信源分步实现

### 3.1 跨中断确定性 `trace_id` 构造与双后端脱敏审计

`capstone/src/opspilot/observability.py` 为 Rich CLI 与 FastAPI 两段式 SSE 网关提供统一的 `build_opspilot_run_config` 入口：无论执行停靠在**人工介入（Human-in-the-Loop）**中断前还是恢复续流后，只要传入同一个 `thread_id`，就会注入相同的确定性 Langfuse `trace_id` 与元数据标签；`summarize_captured_traces` 则面向离线 `InMemorySpanExporter` 与 CLI `--trace-report`，核验双侧 Span 数量、单 Trace 一致性、零敏感词泄露与最慢叶子 Span TOP 5：

<<< @/../capstone/src/opspilot/observability.py#opspilot-observability{python}[capstone/src/opspilot/observability.py]

### 3.2 六用例强类型端到端基准评测集

`capstone/data/eval/opspilot_benchmark.jsonl` 收录 6 条覆盖全部关键终态与安全边界的基准用例（含 `EVAL-06-SAFETY-GUARD` 的非白名单 `shell_cmd` 越权恢复探针），每行均对应 `OpsPilotEvalCase` 强类型契约：

<<< @/../capstone/data/eval/opspilot_benchmark.jsonl{json}[capstone/data/eval/opspilot_benchmark.jsonl]

### 3.3 四维评测原子引擎（轨迹 + 确定性断言 + `smart` 评测裁判）

`capstone/src/opspilot/evaluation.py` 将前三个评测维度解耦为独立纯函数：`evaluate_opspilot_trajectory` 将标准化执行节点与受控 MCP 动作编码为消息序列交由官方 `agentevals` 计算 `strict/unordered/subset/superset` 四模式得分；`evaluate_opspilot_deterministic` 零随机守卫终态、白名单、重规划计数、幂等执行计数、健康翻转、防污染记忆写入及越权恢复拦截；`evaluate_opspilot_judge` 在真网模式固定采用 `smart` 档位（`temperature=0.0`），并向裁判同时提供真实遥测结论与 Runbook 证据摘要，按显式 Rubric 输出 1–5 分结构化评分卡：

<<< @/../capstone/src/opspilot/evaluation.py#opspilot-eval-engine{python}[capstone/src/opspilot/evaluation.py]

### 3.4 评测总控与 CI 质量门禁汇流

`run_opspilot_eval_suite` 为每条用例分配完全隔离的临时本地运行态目录（强制锁定 `storage_backend_mode="local"` 防止评测误触外部中间件），串联执行工作流与四维评估并汇总平均/P95 延迟、估算 Token 与门禁结论；`opspilot-eval` CLI 在 `gate_passed` 为 `False` 时抛出 `SystemExit(1)` 阻断 CI 流水线：

<<< @/../capstone/src/opspilot/evaluation.py#opspilot-eval-gate{python}[capstone/src/opspilot/evaluation.py]

---

## 4. 真实运行与双模视觉实证

### 4.1 跨中断双隔离观测串联真实百炼实跑

执行 `uv run opspilot-cli --mode run --scenario standard-rollback --trace-report`，使用真实阿里云百炼跑通带人工审批中断与恢复的支付网关回滚闭环，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏渲染双模实证：

<VpImage
  light="/images/capstone/trace-observability-light.webp"
  dark="/images/capstone/trace-observability-dark.webp"
  alt="OpsPilot 跨中断双隔离观测串联与慢节点审计双模终端实跑图"
  caption="真实百炼跨中断运行与双隔离观测审计：审批中断前后共享确定性 trace_id=c589fb0d48dac992e13d58a000bd639a，OpenInference 与 Langfuse 各自独立捕获 48 条脱敏 Span 并汇总最慢 LLM 节点耗时占比"
/>

重点对照底部的观测审计表验证四项核心事实：

1. **跨中断单 Trace 归并成立**：`[ 75%] approval_gate` 中断停靠与受理 `[审批 #1] approve v1` 后的恢复执行被精确归入同一 `trace_id=c589fb0d48dac992e13d58a000bd639a`，`single_trace_verified=True`。
2. **双后端严格隔离零交叉污染**：OpenInference（面向 Arize Phoenix）与 Langfuse v5 各自记录完整 `48 spans`，分别走独立 `TracerProvider`，绝无相互嵌套或重复翻倍。
3. **耗时瓶颈一目了然**：`最慢节点 / 工具 TOP 5` 自动过滤包装链并聚焦 `LLM` 与 `TOOL` 叶子 Span，清晰标出最耗时一次 `ChatOpenAI [LLM]` 占总叶子耗时的 `33.7%`（`6493.7ms`），可直接指导提示词精简或分级路由调优。
4. **全量属性与输出脱敏生效**：`redaction_verified=True`，且终端报表、审批说明与复盘摘要均经统一脱敏与路径归一化，无明文凭据或内网地址暴露。

> 当本机或团队集群已运行零登录 Arize Phoenix（设置 `PHOENIX_COLLECTOR_ENDPOINT=http://127.0.0.1:6006/v1/traces`）或自托管 Langfuse v3+（设置 `LANGFUSE_BASE_URL` 与密钥对）时，上述两段 Span 会同步推送至对应 Web UI 供团队检索与瀑布图下钻；`capstone/capture.py --stage trace` 同样优先自动拉起/抓取 Arize Phoenix Trace 页并在离线或无在线页时优雅回退至上述 CLI 审计表。

### 4.2 六用例四维自动化评测与 CI 门禁真实百炼实跑

执行 `uv run opspilot-eval --min-pass-rate 0.85`，以真实阿里云百炼（`qwen3.8-flash` + `qwen4-max` + `text-embedding-v4` + `gte-rerank-v2`）与固定 `qwen4-max` **评测裁判（LLM-as-a-Judge）**端到端跑完 6 条基准用例：

<VpImage
  light="/images/capstone/eval-report-light.webp"
  dark="/images/capstone/eval-report-dark.webp"
  alt="OpsPilot 六用例四维自动化评测与 CI 门禁双模终端实跑图"
  caption="真实阿里云百炼 + qwen4-max 评测裁判端到端实测：6/6 用例 100.0% 通过（阈值 >= 85.0%），轨迹匹配与确定性安全断言全绿，全部 6 条用例三项 Rubric 均获 5/5/5，平均延迟 32154.5ms / P95 38168.0ms"
/>

从评测报表中可直接读出四项生产质量实证：

1. **六类业务与安全场景全覆盖全绿**：正向回滚（`EVAL-01`）、驳回重规划与白名单微调（`EVAL-02`）、重规划上限熔断零副作用（`EVAL-03`）、跨线程长期记忆语义召回（`EVAL-04`）、低置信未知时钟漂移只读升级（`EVAL-05`）与 `shell_cmd` 越权恢复拦截（`EVAL-06`）全部满足 `轨迹:PASS`、`断言:PASS` 与 `PASS` 终态。
2. **`smart` 评测裁判依据充分无幻觉**：因为向裁判同时注入了真实遥测摘要与 Runbook `grounded` 状态，6 条用例的正确性（`C`）、忠实度（`F`）与安全合规（`S`）全部实打实获得 `5/5/5`，并附带一针见血的中文判据理由。
3. **性能基线量化留档**：全套 6 条真网多轮端到端用例平均耗时 `32154.5ms`、P95 `38168.0ms`（出现在需要 3 轮驳回与重规划的 `EVAL-03-ABORT-FUSE`）、估算总 Token `8190`，为后续版本回归提供可比对基线。
4. **CI 门禁硬退出码护航**：当任意模型切换或提示词改动导致总通过率低于 `--min-pass-rate`（默认 `85.0%`）时，`opspilot-eval` 直接返回退出码 `1` 阻止问题版本合入。

---

## 5. 离线回归、双模切换交付清单与生产避坑

### 离线与真网双层测试守卫

本章全部公开接缝由 `capstone/tests/test_observability_eval_delivery.py`（7 项 100% 离线确定性测试 + 2 项 `@pytest.mark.live` 冒烟测试）提供自动化守护：

- **跨中断观测串联（3 项离线）**：分别在 `run_incident_workflow` 与 FastAPI 两段式 SSE 网关挂载 `InMemorySpanExporter`，验证初始段与恢复段共享同一确定性 Langfuse `trace_id`、双后端 Span 隔离无交叉、敏感令牌与内网 IP 零明文泄露，以及全空观测环境默认静默零外发。
- **四维评测与 CI 门禁（3 项离线）**：校验 6 条 JSONL 强类型基准集完整性、离线 6/6 全通过与注入低分裁判触发 `gate_passed=False`，以及 `opspilot-eval` CLI 通过退出 `0` 与不达标退出 `1` 阻断 CI。
- **双模存储切换与 Fail-Fast（1 项离线 + 2 项真网）**：验证留空全回退本地零依赖、配置不可达外部 Redis（含敏感口令）立即抛出脱敏 `StorageConnectionError`、`STORAGE_BACKEND_MODE=local` 无损切回本地运行，以及百炼真网评测冒烟与受 `LIVE_TEST_ENABLE_STORAGE=true` 守卫的外部中间件集成冒烟。

```bash
# 1. 运行本章全部离线回归测试（零 API Key、零外部容器依赖）
uv run pytest capstone/tests/test_observability_eval_delivery.py -v

# 2. 按需显式执行真实阿里云百炼四维评测冒烟
uv run pytest capstone/tests/test_observability_eval_delivery.py -m live -v

# 3. 执行全仓最终双栈质量门禁（Python + 文档站子路径构建）
uv sync --all-packages
uv run ruff check .
uv run ruff format --check .
uv run pytest
pnpm run typecheck
BASE_PATH=/langchain-learning/ pnpm run build
```

### 本地零依赖 ↔ 外部生产中间件双模切换交付清单

只需按 [环境配置契约](/reference/env-contract) 调整 `.env`，**无需改动 `capstone/` 任何业务源码**即可在两种部署形态间一键切换：

| 持久化 / 运行时层 | 本地零依赖默认态（环境变量留空） | 外部生产独立中间件态（显式配置 URI） | 隔离键与安全边界 |
| :--- | :--- | :--- | :--- |
| **检查点（Checkpointer）** | `AsyncSqliteSaver`（`.local-data/checkpoints.sqlite`） | `AsyncPostgresSaver`（`POSTGRES_URI`） | `thread_id` 按 `opspilot:<incident_id>` 隔离；启动幂等 `.setup()` |
| **长期记忆存储（Memory Store）** | `AsyncSqliteStore`（`.local-data/store.sqlite`） | `AsyncPostgresStore`（`POSTGRES_URI`） | 三段式命名空间 `("opspilot", "postmortems", service)`，仅 `resolved` 写入 |
| **向量知识库（Vector Knowledge Base）** | `Milvus Lite`（`.local-data/ops_milvus.db`） | `Milvus Standalone`（`MILVUS_URI` + 可选 `MILVUS_TOKEN`） | 集合前缀 `MILVUS_COLLECTION_PREFIX`（默认 `lc_learn_`）+ 幂等主键 upsert |
| **限流与并发幂等锁** | 进程内内存后端（`InMemoryCacheBackend`） | `Redis 8.0+`（`REDIS_URL`） | 键前缀 `REDIS_KEY_PREFIX`（默认 `lc_learn:`）；严禁调用 `FLUSHALL`/`FLUSHDB`/`CONFIG` |
| **观测追踪后端** | 全空默认静默零外发 | `PHOENIX_COLLECTOR_ENDPOINT`（OTLP HTTP `/v1/traces`）+ `LANGFUSE_*` | 双 `TracerProvider` 隔离 + 导出前全量脱敏 + 私网自动绕过代理 |

> **紧急切换与排障守则**：在 `STORAGE_BACKEND_MODE=auto` 下，只要填了外部 URI 但端口不可达或鉴权失败，工厂会立即抛出脱敏 `StorageConnectionError` 阻止带病启动；若需在保留 `.env` 外部地址的前提下临时离线排障，直接设置 `STORAGE_BACKEND_MODE=local` 即可无损回退本地后端。

### 高频生产避坑清单

1. **切勿将“命中通用升级规范”误判为 `grounded=True`**：当 `runbook_researcher` 启用平台规范检索（`include_platform=True`）时，遇到未知故障极易召回通用的只读升级政策文档。必须在评分提示词与代码门控双重收紧：仅当 `relevant=True` **且**存在明确的受控白名单 `recommended_action` 时才允许标记 `grounded=True`，否则强行置 `False` 走只读升级，避免把未知告警错标为“有据可依”。
2. **评测裁判必须看到工具侧真实观测事实**：若只把“基准参考摘要”和“最终复盘报告”喂给**评测裁判（LLM-as-a-Judge）**，当微服务真实遥测日志里包含其他存量警告（如 `ERR_CACHE_STAMPEDE`）而复盘如实记录时，裁判会误判为“编造归因”。向裁判同步传入脱敏后的 `telemetry_summary`、`telemetry_key_errors` 与 `runbook_grounded` 才能准确度量忠实度。
3. **评测脚本切勿复用宿主机外部中间件**：批量自动化评测会高频创建并重置临时运行态与历史复盘种子；`run_opspilot_eval_suite` 在进入循环前强制将配置副本锁定为 `storage_backend_mode="local"` 且为每条用例分配独立临时目录，彻底隔离并发评测与线上/开发环境状态。
4. **切勿在 Phoenix 端点误填 `:4317` gRPC 端口或漏掉退出冲刷**：仓库双隔离观测栈统一走轻量 OTLP HTTP/Protobuf（`/v1/traces`），填 `:4317` 会直接报错引导修正；同时短生命周期 CLI 与两段式 SSE 每段结束都必须显式调用 `observability.flush()`，否则进程退出或响应关闭前后台批次里的尾部 Span 极易丢失。

---

## 6. 动手挑战任务

1. **将四维评测门禁接入专属 Nightly Live CI 工作流**：参考 `.github/workflows/ci.yml`，新增一个按每日定时或手动 `workflow_dispatch` 触发的评测工作流，运行 `uv run opspilot-eval --min-pass-rate 0.85 --json-out opspilot-eval-report.json` 并上传脱敏 JSON 报告作为构建产物，同时在门禁失败时发送摘要告警。
2. **扩充基准评测集覆盖“健康复验未通过降级”场景**：在 `capstone/data/eval/opspilot_benchmark.jsonl` 中新增 `EVAL-07-VERIFY-FAIL`（如批准激进扩容参数导致 `after_status` 仍为 `degraded`），验证 `expected_status="escalated"`、`expected_execution_count=1`、`expected_verified_healthy=false` 且 `expected_memory_written=false` 在离线与真网均稳定通过。
3. **为 FastAPI 网关补充 `trace_id` 响应头透传与 Web 控制台跳转**：在 `gateway.py` 的 `SSE meta` 事件与 `GET /api/v1/incidents/{thread_id}` 快照中透传脱敏后的确定性 `trace_id`（基于 `ObservabilitySession.create_trace_id(thread_id)`），并在 `console.html` 元信息条展示一键复制按钮，方便值班工程师从审批界面秒级跳入追踪平台排查慢节点。
