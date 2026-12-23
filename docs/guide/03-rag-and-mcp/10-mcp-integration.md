---
title: Lab 10 · 内置 langchain[mcp] 与双传输 FastMCP 桥接
sidebarTitle: Lab 10 · 内置双传输 MCP
order: 10
description: 基于 LangChain 1.7 主包内置 langchain[mcp]（MCPAdapter 与 MCPToolArtifact）与 FastMCP 自建本地 stdio 只读 SQLite 资产库和网络 Streamable HTTP 工单服务端，实证路径安全校验、纯异步工具聚合、多服务命名空间前缀隔离与协议级错误容错自愈。
---

# Lab 10 · 内置 `langchain[mcp]` 与双传输 FastMCP 桥接

## 1. 业务场景与交付目标

在企业生产运维体系中，Agent 往往需要同时跨接两类形态迥异的外部能力：**本地或同机部署的只读敏感数据源**（例如受限 SQLite / 本地资产快照，必须通过受控子进程暴露且严禁写入）与**跨网络部署的业务写操作微服务**（例如故障工单系统，经标准 HTTP 协议暴露并执行严格的字段校验）。若每个系统都手写一套定制 HTTP 客户端与 `@tool` 适配层，不仅胶水代码激增，还会埋下本地命令注入、多服务工具重名以及工具报错拖垮整条调用链等生产隐患。

本**实验单元（Lab）**（`lab-10-mcp-integration`）围绕**统一桥接只读库与工单服务**微场景，完全基于 LangChain 1.7 主包内置的 `langchain[mcp]`（`from langchain.mcp import MCPAdapter, MCPToolArtifact`，**严禁引入已停更且存在依赖冲突的 `langchain-mcp-adapters`**）与 FastMCP 4，端到端交付双传输纯异步工具桥接方案：

- **本地 `stdio` 只读 SQLite 资产库 Server（`lab-10-cmdb-stdio`）**：内嵌确定性服务资产与值班表初始化器，查询连接强制启用 SQLite URI 只读模式（`mode=ro` + `PRAGMA query_only = ON`），从引擎层拒绝一切写入操作，并通过返回结构化字典自动填充 `MCPToolArtifact["structured_content"]`；
- **网络 `Streamable HTTP` 工单 Server（`lab-10-ticket-http`）**：经 FastMCP `http_app(path="/mcp", transport="streamable-http")` 暴露 `create_incident_ticket`、`list_incident_tickets`、`get_ticket_detail`，配套进程内随机空闲端口（端口 `0`）`uvicorn` 异步上下文管理器实现零冲突一键启停；
- **`MCPAdapter` 安全校验、纯异步聚合与前缀隔离**：通过 `AsyncExitStack` 组合 `MCPAdapter(Path(...))` 与 `MCPAdapter("http://...")` 聚合纯异步 `StructuredTool` 并全链路以 `ainvoke` 驱动 `create_agent`；同时实证裸 `str` 本地路径立即触发 `ValueError` 拦截，以及 `MCPAdapter(MCPConfig)` 自动为多服务工具追加 `cmdb_` / `tickets_` 命名空间前缀；
- **协议级错误自愈（`error-resilience`）**：当工单 MCP 服务端抛出 `ToolError`（MCP `isError=True`）时，`MCPAdapter` 自动将其转化为 `ToolMessage(status="error")` 回传模型，驱动异步 Agent 读懂错因并修正参数重试成功。

### 前置依赖与一键运行命令

- **前置依赖**：Python 3.12+（默认 3.13）、已完成根目录 `uv sync --all-packages`；两个 FastMCP 服务端均在本地自包含拉起，无需 Docker。运行真网实证需在 `.env` 配置 `DASHSCOPE_API_KEY`（详见 [环境配置契约](/reference/env-contract)）。

```bash
# 1. 运行离线确定性单测（实跑真实 stdio + 随机端口 Streamable HTTP + 离线测试替身，零密钥通过）
uv run pytest labs/lab-10-mcp-integration -v

# 2. 真实百炼实跑：双传输异步联动（查资产 -> 建 P0 工单）+ 载荷审计 + MCPConfig 前缀对照
uv run lab-10-mcp-bridge --scenario bridge --tier fast

# 3. 真实百炼实跑：非法级别 CRITICAL 触发 MCP ToolError -> status=error 自愈修正为 P1 建单
uv run lab-10-mcp-bridge --scenario error-resilience --tier fast

# 4. 执行阿里云百炼 qwen3.8-flash 真网双场景端到端冒烟测试
uv run pytest labs/lab-10-mcp-integration -m live -v
```

---

## 2. 核心架构图与机制精讲

下图展示了从异步 `create_agent`、`MCPAdapter` 安全校验与多服务聚合边界、双传输 FastMCP 服务端到底层存储与模型底座的四层协作架构（可切换右上角深浅主题对比查看）：

<VpImage
  light="/images/lab-10/mcp-dual-transport-light.webp"
  dark="/images/lab-10/mcp-dual-transport-dark.webp"
  alt="Lab 10 内置 langchain[mcp] 双传输异步桥接四层架构图"
  caption="异步 create_agent、MCPAdapter 安全边界、本地 stdio(Path) 只读库与网络 Streamable HTTP(/mcp) 工单服务四层架构"
/>

### 双传输选型与多服务聚合方式对照

| 对比维度 | 本地 `stdio`（资产库） | 网络 `Streamable HTTP`（工单中心） |
| :--- | :--- | :--- |
| **典型定位** | 同机受限只读工具、本地 CLI/SQLite/文件桥接 | 跨进程/跨主机共享微服务、多 Agent 复用业务写接口 |
| **`MCPAdapter` 安全入参** | 必须传 `Path(...)`、`PythonStdioTransport` 或 `MCPConfig` | 直接传 `http://` / `https://` URL 字符串（如 `/mcp`） |
| **裸字符串传入结果** | **立即抛出 `ValueError` 拦截**（防止配置/用户输入误拉起本地子进程） | 经 `AnyUrl` + scheme 白名单校验放行 |
| **生命周期特征** | 随客户端上下文自动拉起与回收子进程，且默认净化环境变量 | 独立 HTTP 服务进程托管（本 Lab 通过端口 `0` 进程内 `uvicorn` 自包含闭环） |

| 聚合模式 | 工具命名行为 | 适用场景 |
| :--- | :--- | :--- |
| **`AsyncExitStack` 组合多个单服务 `MCPAdapter`** | 保留原始工具名（如 `get_service_profile`、`create_incident_ticket`） | 已确认工具名全局唯一、希望按服务端独立控制超时或连接生命周期 |
| **声明式 `MCPAdapter(MCPConfig)` 多服务配置** | 自动附加 `<server>_` 命名空间前缀（如 `cmdb_get_service_profile`、`tickets_create_incident_ticket`） | 接入多个第三方或跨团队 MCP Server，必须从协议层杜绝同名工具覆盖冲突 |

> **为什么不再使用 `langchain-mcp-adapters`？** LangChain 1.7 已将官方 MCP 适配能力收归主包 `langchain[mcp]`（底层直连 FastMCP，原生支持 `MCPToolArtifact`、协议错误转 `ToolMessage(status="error")` 与中断式 Elicitation），避免了独立旧包停更及与 `langgraph-cli[inmem]` 间的 `mcp` 版本冲突。

---

## 3. 单一信源分步实现

> 以下核心实现均由 VitePress 构建期从通过 `pytest` 校验的真实 Python 源码切片直引，确保教程与代码 100% 一致。

### 步骤 1：构建本地 `stdio` 只读 SQLite 服务资产 FastMCP 服务端

`open_readonly_cmdb_connection` 同时启用 SQLite URI `mode=ro` 与 `PRAGMA query_only = ON` 锁死只读边界；`main` 通过 `show_banner=False, log_level="CRITICAL"` 防止服务端日志污染父进程标准错误流：

<<< @/../labs/lab-10-mcp-integration/src/lab_10_mcp_integration/cmdb_stdio_server.py#cmdb-readonly-stdio{python}[labs/lab-10-mcp-integration/src/lab_10_mcp_integration/cmdb_stdio_server.py]

### 步骤 2：构建网络 `Streamable HTTP` 工单服务端与随机空闲端口托管器

`create_incident_ticket` 在严重级别不属于 `P0/P1/P2/P3` 或收到 `simulate_error` 时主动抛出 `ToolError`（FastMCP 转为 MCP `isError=True`）；`run_ticket_http_server` 绑定 `127.0.0.1:0` 获取系统空闲端口拉起 `uvicorn`，退出上下文时优雅停止任务并释放套接字与 SQLite 连接：

<<< @/../labs/lab-10-mcp-integration/src/lab_10_mcp_integration/ticket_http_server.py#ticket-streamable-http{python}[labs/lab-10-mcp-integration/src/lab_10_mcp_integration/ticket_http_server.py]

### 步骤 3：显式验证裸字符串路径拦截与多服务 `MCPConfig` 前缀隔离

`verify_bare_string_path_rejected` 实证将本地脚本裸字符串传给 `MCPAdapter` 立即抛 `ValueError`；`build_mcp_config` 以标准 `mcpServers` 结构声明 `cmdb`（`stdio`）与 `tickets`（`http`），交由 `MCPAdapter(config)` 自动注入 `cmdb_` / `tickets_` 工具前缀：

<<< @/../labs/lab-10-mcp-integration/src/lab_10_mcp_integration/bridge.py#mcp-config-namespace{python}[labs/lab-10-mcp-integration/src/lab_10_mcp_integration/bridge.py]

### 步骤 4：双传输纯异步工具聚合、载荷提取与 `create_agent` 执行

`open_mcp_bridge_tools` 在 `AsyncExitStack` 中统一管理两端适配器，通过 `await adapter.list_tools()` 产出纯异步 `StructuredTool`；`extract_tool_audits` 从每条 `ToolMessage` 提取 `status` 与 `artifact["structured_content"]`，`arun_mcp_bridge` 全链路以 `await agent.ainvoke(...)` 驱动并判定是否完成错误自愈：

<<< @/../labs/lab-10-mcp-integration/src/lab_10_mcp_integration/bridge.py#mcp-adapter-bridge{python}[labs/lab-10-mcp-integration/src/lab_10_mcp_integration/bridge.py]

---

## 4. 真实运行与双模视觉实证

以下两组双模终端截图均由 `capture.py` 真实调用阿里云百炼 `qwen3.8-flash` 驱动本地 `stdio(Path)` 与回环随机端口 `Streamable HTTP(/mcp)` 双服务端实跑产出，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏导出为 2x 无损 WebP（全程无 `LangChainBetaWarning` 或子进程杂讯污染）。

### 实证 1：双传输异步联动、结构化载荷提取与 `MCPConfig` 前缀对照（`bridge`）

<VpImage
  light="/images/lab-10/mcp-bridge-light.webp"
  dark="/images/lab-10/mcp-bridge-dark.webp"
  alt="Lab 10 bridge 场景终端图：展示路径安全拦截结果、AsyncExitStack 与 MCPConfig 前缀对照表、3 步跨传输工具结构化载荷及最终 P0 建单汇总"
  caption="实跑 bridge：横跨 stdio 只读 SQLite 与 Streamable HTTP 工单服务 3 步异步建单成功，同时对比无前缀与 cmdb_/tickets_ 命名空间隔离"
/>

重点剖析上图三大工程实证点：

- **路径红线与命名空间对照一目了然**：顶部明确记录裸 `str` 路径已触发 `ValueError` 安全拦截；首张表格直观对比 `AsyncExitStack`（原名 6 个工具）与 `MCPConfig`（自动加 `cmdb_` / `tickets_` 前缀的 6 个工具），工程团队接入多外部服务时可直接切换为 `MCPConfig` 杜绝重名冲突。
- **跨传输真实联动 + 强结构化载荷还原**：`#1 get_service_profile` 与 `#2 list_oncall_contacts` 经本地 `stdio` 返回带 `readonly_mode: true`、`transport: "stdio"` 的 `MCPToolArtifact["structured_content"]`（核查出 `payment-gateway` P99 预算 `400ms` 与主值班人林致远）；`#3 create_incident_ticket` 经 `Streamable HTTP`（`http://127.0.0.1:8259/mcp`）落地工单 `INC-2026-0001` 并返回 `transport: "streamable-http"` 结构化回执。

### 实证 2：协议级工具错误（`status="error"`）拦截与异步 Agent 自愈重试（`error-resilience`）

<VpImage
  light="/images/lab-10/mcp-error-resilience-light.webp"
  dark="/images/lab-10/mcp-error-resilience-dark.webp"
  alt="Lab 10 error-resilience 场景终端图：展示首次传入非法级别 CRITICAL 被工单 MCP 服务端拦截转为 status=error ToolMessage，Agent 读懂提示修正为 P1 后重试建单成功"
  caption="实跑 error-resilience：第 #3 步非法级别 CRITICAL 触发 MCP ToolError -> ToolMessage(status=error)，第 #4 步 Agent 自动修正为 P1 建单成功"
/>

重点剖析协议容错机制的价值：

- **业务校验失败不再把整个 Agent 进程炸崩**：第 `#3` 步传入上游原始非标严重级别 `'CRITICAL'` 时，工单服务端抛出 `ToolError`，`MCPAdapter` 捕获协议 `isError=True` 并将其封装为 `status="error"` 的 `ToolMessage`（完整保留 `"工单严重级别非法：仅允许 P0/P1/P2/P3，收到 'CRITICAL'..."` 提示）。
- **模型基于结构化错误提示自主纠偏**：第 `#4` 步 `qwen3.8-flash` 读取错误反馈后，保持原服务与主值班人 `@chen.siqi` 不变，主动把 `severity` 修正为合规的 `'P1'` 并再次调用 `create_incident_ticket`，成功产出 `INC-2026-0001`（`status: "OPEN"`）并在终态如实汇报自愈全过程。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_mcp_integration.py` 中，5 项默认离线单测经 `monkeypatch` 隔离宿主机密钥，在 `tmp_path` 下启动**真实的本地 `stdio` 只读 SQLite 子进程**与**真实的随机端口 `Streamable HTTP` 服务端**，仅将对话模型替换为**离线测试替身（Offline Test Double）** `ScriptedToolChatModel`，实现零 API Key 的全协议栈真链路回归：

- **SQLite 只读硬约束**：打开 `open_readonly_cmdb_connection` 验证正常查询并断言任何 `UPDATE` 写入均抛出 `sqlite3.OperationalError`；
- **安全路径边界断言**：直接向 `MCPAdapter` 传入 `str(CMDB_STDIO_SCRIPT)` 断言立即抛出 `ValueError`；
- **纯异步工具与 `MCPConfig` 前缀校验**：直接以裸 `Path(...)` 拉起本地服务并校验全部发现工具满足 `coroutine is not None and func is None`，同时校验 `MCPAdapter(build_mcp_config(...))` 输出 `cmdb_*` 与 `tickets_*` 前缀；
- **跨传输载荷提取与协议容错自愈**：分别编排正常三步联动与 `CRITICAL` → `status="error"` → `P1` 自愈轨迹，断言 `MCPToolArtifact["structured_content"]` 字段完整且 `recovered_from_error is True`。

### 生产高频避坑清单

1. **误用同步 `agent.invoke(...)` 调用 `MCPAdapter` 工具直接报错**：`MCPAdapter.list_tools()` 产出的 `StructuredTool` 仅注册 `coroutine`（`func=None`），调用同步 `invoke` 会触发 `NotImplementedError`；生产服务与测试必须全链路使用 `await agent.ainvoke(...)` 或 `async for ... in agent.astream(...)`。
2. **向 `MCPAdapter` 传递用户可控或外部配置读入的裸字符串**：`MCPAdapter` 刻意拒绝非 `http`/`https` 字符串以防命令执行风险；凡需启动本地 `stdio` 子进程，一律显式构造 `Path(...)`、`PythonStdioTransport` 或 `MCPConfig`。
3. **`stdio` 子进程默认使用净化环境变量并向 `stderr` 输出日志**：`mcp.client.stdio` 启动子进程时会剥离大部分宿主机环境变量（包括自定义业务变量），敏感路径或运行参数应通过显式 CLI 参数（如 `--db-path`）或 `PythonStdioTransport(env=...)` 传入，并在服务端将日志级别调至 `CRITICAL` 且设置 `show_banner=False`，避免污染父进程输出流。
4. **`langchain.mcp` 处于 Beta 命名空间首次导入触发 `LangChainBetaWarning`**：在 CLI 入口或统一适配层导入点用 `warnings.catch_warnings()` 定向收口该告警，既保留清晰架构边界又不污染终端与日志采集系统。
5. **硬编码本地测试端口导致 CI 并发冲突**：测试或自包含演示拉起 `Streamable HTTP` 服务端时切勿写死 `8000` / `8765`，务必像 `run_ticket_http_server` 一样先绑定端口 `0` 交由操作系统分配空闲端口，并在 `finally` 中优雅停止 `uvicorn` 与关闭监听套接字。

---

## 6. 动手挑战任务

1. **补充只读 MCP Resource 与 Prompt 模板暴露**：在 `cmdb_stdio_server.py` 中新增一个 `@mcp.resource("cmdb://services/{service_id}/slo")` 只读资源与一个 `@mcp.prompt` 故障通报模板，通过 `adapter.client.read_resource(...)` 与 `get_prompt(...)` 在 `arun_mcp_bridge` 中读取并注入 Agent 上下文，体会 MCP Tools / Resources / Prompts 三原语的职责边界。
2. **将主执行链路切换为声明式 `MCPConfig` 与按工具标签过滤**：改造 `arun_mcp_bridge` 使其直接基于 `MCPAdapter(build_mcp_config(...))` 驱动 `create_agent`（适配 `cmdb_*` / `tickets_*` 工具名），并为只读巡检角色过滤掉 `tickets_create_incident_ticket` 写工具，新增 1 条离线单测验证只读角色无法触发建单操作。
3. **接入 HTTP Bearer Token 鉴权与超时容错验证**：为 `ticket_http_server.py` 增加轻量 ASGI 鉴权中间件校验 `Authorization: Bearer <token>` 请求头（缺失或错误返回 `401`），在客户端侧通过 `MCPConfig` 的 `headers` 字段注入凭据占位符并验证鉴权失败或工具超时场景下 `MCPAdapter` 的错误转化行为。
