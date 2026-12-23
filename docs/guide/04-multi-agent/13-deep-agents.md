---
title: Lab 13 · 深度智能体（Deep Agent）规划、沙箱文件系统与 Skills 集成
sidebarTitle: Lab 13 · 深度智能体与 Skills
order: 13
description: 基于 deepagents 0.7+（create_deep_agent）围绕多文件需求分析与设计文档生成微场景，完整演练 opt-in 规划清单、虚拟沙箱权限隔离、低阈值大输出自动落盘、Skills 渐进式披露与 LangGraph CompiledSubAgent 集成。
---

# Lab 13 · 深度智能体（Deep Agent）规划、沙箱文件系统与 Skills 集成

## 1. 业务场景与交付目标

当任务从“单轮问答或短链工具调用”升级为**跨多份工程文档分析、遵循企业写作规范、查阅大体积历史故障日志并交付数千字技术设计文档**的长周期研发工作流时，常规 ReAct 循环很快会撞上四道硬墙：

1. **长程步骤漂移**：缺乏结构化任务规划清单，模型在多文件来回切换时容易漏做章节核验或忘记关键约束；
2. **超大工具返回值撑爆上下文**：动辄数千字符的历史事故日志直接塞进消息历史，不仅推高 Token 成本，还会把早期需求与规范冲出注意力中心；
3. **一次性塞入全部规范与文件导致 Prompt 臃肿**：如果把所有写作模板和参考文档都硬编码进系统提示词，每轮推理都在为当前步骤无关的内容买单；
4. **文件系统安全失控**：若直接把宿主机磁盘或 Shell `execute` 权限交给 Agent，一次误写就可能篡改只读输入资料甚至执行高危命令。

本**实验单元（Lab）**（`lab-13-deep-agents`）仅在本包独立引入 `deepagents>=0.7.0`（保持公共底座包轻量），围绕**多文件需求分析与设计文档生成**微场景，在自包含虚拟沙箱工作区上端到端串联**深度智能体（Deep Agent）**的五大核心机制与双子代理协同：

- **显式 opt-in 规划清单**：针对 `deepagents 0.7+` 的最新变更，通过 `middleware=[TodoListMiddleware(), ...]` 显式挂载 `write_todos` 追踪多阶段进度；
- **POSIX 虚拟沙箱与细粒度读写红线**：采用 `FilesystemBackend(virtual_mode=True)` + `FilesystemPermission` 先匹配先胜规则，强制 `deny write` `/inputs/**` 与 `/skills/**`，仅放行 `/outputs/**` 与 `/large_tool_results/**`，同时显式剔除 `execute` 与 `delete` 工具；
- **低阈值大输出自动落盘驱逐**：覆写 `FilesystemMiddleware(tool_token_limit_before_evict=200)`（阈值 `800` 字符），调用历史事故日志工具后 100% 确定性驱逐落盘至 `/large_tool_results/<id>` 并由主代理用 `read_file(offset, limit)` 分段回读；
- **Skills 渐进式披露**：经 `skills=["/skills/"]` 启用 `SkillsMiddleware`，首轮仅暴露技能目录摘要，主代理按需 `read_file` 加载完整 `/skills/tech-spec-writer/SKILL.md` 模板；
- **声明式 `SubAgent` + LangGraph `CompiledSubAgent` 双子代理协同**：主代理采用 `smart` 档（`qwen4-max`）、只读需求盘点 `SubAgent`（`requirements_analyst`）采用 `fast` 档（`qwen3.8-flash`），再接入自定义的 2 节点纯确定性 LangGraph `StateGraph` 审查子图（`design_compliance_auditor`）核查 5 大必含章节与 4 项合规基线并回传强类型 `DesignAuditResult`。

### 前置依赖与一键运行命令

- **前置依赖**：Python 3.12+（默认 3.13）、已完成根目录 `uv sync --all-packages`；运行真网实证需在 `.env` 配置 `DASHSCOPE_API_KEY`（详见 [环境配置契约](/reference/env-contract)）。

```bash
# 1. 运行离线确定性单测（覆盖 5 大机制、权限拦截、无 Shell execute 与确定性审查子图）
uv run pytest labs/lab-13-deep-agents -v

# 2. 真实百炼实跑（主代理 qwen4-max + 盘点子代理 qwen3.8-flash，自动隔离至临时沙箱）
uv run lab-13-deep-agent --tier smart

# 3. 指定持久化输出目录查看生成的 /outputs/design-spec.md 全文
uv run lab-13-deep-agent --tier smart --workspace .local-data/lab13-preview

# 4. 执行阿里云百炼真网端到端冒烟测试
uv run pytest labs/lab-13-deep-agents -m live -v
```

---

## 2. 核心架构图与机制精讲

下图展示了 `create_deep_agent` 如何以分层中间件将规划清单、渐进式技能、权限拦截、大输出驱逐与双子代理（声明式 `SubAgent` + LangGraph `CompiledSubAgent`）收敛到统一的 POSIX 虚拟沙箱后端：

<VpImage
  light="/images/lab-13/deep-agent-arch-light.webp"
  dark="/images/lab-13/deep-agent-arch-dark.webp"
  alt="Lab 13 深度智能体（Deep Agent）四层架构图：展示主深度智能体与 TodoList/Skills、沙箱中间件权限与大输出驱逐、双子代理隔离协同以及虚拟沙箱目录边界"
  caption="深度智能体（Deep Agent）四层分层架构与 LangGraph CompiledSubAgent 集成边界"
/>

### `deepagents 0.7+` 关键机制与安全权衡对照表

| 能力维度 | `lab-13-deep-agents` 落地方式 | 工程价值与安全权衡 |
| :--- | :--- | :--- |
| **规划清单（`TodoListMiddleware`）** | **`0.7+` 改为 opt-in**，显式传入 `middleware=[TodoListMiddleware(), ...]` | 仅在需要长程里程碑追踪时按需启用，避免简单任务额外消耗规划轮次 |
| **虚拟沙箱与权限（`FilesystemPermission`）** | `FilesystemBackend(virtual_mode=True)` + 先匹配先胜 `deny`/`allow` 规则 + 移除 `execute`/`delete` | 零宿主机命令执行风险，跨 Windows/Linux 统一前导 `/` POSIX 虚拟路径；若未来确需代码执行再切换隔离容器沙箱 |
| **大输出自动落盘** | 覆写 `FilesystemMiddleware(tool_token_limit_before_evict=200)`（`4 × 200 = 800` 字符） | 防止大体积日志/检索结果冲爆主对话上下文，转存 `/large_tool_results/<id>` 供按需分页回读 |
| **渐进式技能（`SkillsMiddleware`）** | `skills=["/skills/"]` 仅注入 Frontmatter 索引，命中领域后再 `read_file` 加载 `SKILL.md` | 技能库扩至数十份时初始系统提示词依然精简稳定 |
| **双子代理协同** | 声明式只读 `SubAgent`（`fast` 档）+ 纯确定性 2 节点 LangGraph `CompiledSubAgent` | 灵活文本盘点交廉价 `fast` 模型，强合规门禁交零幻觉 LangGraph 子图并经 `structured_response` 自动 JSON 回传 |

---

## 3. 单一信源分步实现

> 以下核心源码均在文档构建期由 VitePress 从通过 `pytest` 校验的真实 Python 文件切片直引，确保正文与代码 100% 同源。

### 步骤 1：沙箱种子复制、读写权限红线与大输出日志工具

`prepare_workspace` 每次运行均将只读种子复制到独立沙箱目录；`build_workspace_permissions` 严格把 `deny write /inputs/** & /skills/**` 放在规则表最前（先匹配先胜），并放行 `/outputs/**` 与 `/large_tool_results/**`：

<<< @/../labs/lab-13-deep-agents/src/lab_13_deep_agents/workspace.py#workspace-sandbox-permissions{python}[labs/lab-13-deep-agents/src/lab_13_deep_agents/workspace.py]

### 步骤 2：自定义 2 节点纯确定性 LangGraph `CompiledSubAgent`

`CompiledSubAgent` 要求自定义子图状态包含 `messages` 键；只要在终态节点写入非空 Pydantic `structured_response`，`deepagents` 就会自动将其 JSON 序列化作为父代理 `task` 工具的返回结果，实现“强确定性工程审查 + 深度智能体自主修补”的无缝闭环：

<<< @/../labs/lab-13-deep-agents/src/lab_13_deep_agents/auditor.py#compiled-subagent-auditor{python}[labs/lab-13-deep-agents/src/lab_13_deep_agents/auditor.py]

### 步骤 3：装配 `create_deep_agent`（opt-in Todo + 低阈值驱逐 + 双子代理）

注意在 `middleware` 中替换 `FilesystemMiddleware` 时**必须同时传入 `permissions=main_perms` 与 `tools=SAFE_MAIN_FS_TOOLS`**，否则会覆盖外层权限设置或重新暴露默认的 `execute` 工具：

<<< @/../labs/lab-13-deep-agents/src/lab_13_deep_agents/agent.py#build-deep-agent{python}[labs/lab-13-deep-agents/src/lab_13_deep_agents/agent.py]

---

## 4. 真实运行与双模视觉实证

下方双模终端图由 `capture.py` 真实调用阿里云百炼 `qwen4-max`（主深度智能体）与 `qwen3.8-flash`（只读需求盘点子代理）运行生成，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏导出为 2x 无损 WebP：

<VpImage
  light="/images/lab-13/deep-agent-run-light.webp"
  dark="/images/lab-13/deep-agent-run-dark.webp"
  alt="Lab 13 深度智能体真实百炼终端实跑图：展示 TodoList 5/5 完成、tech-spec-writer 渐进加载、大输出自动驱逐 2 个文件并分段回读、只读权限零篡改、双子代理协同及 7502 字符设计文档 100/100 通过审查"
  caption="实跑 smart：qwen4-max 主代理 + qwen3.8-flash 盘点子代理 + LangGraph 确定性审查子图，6 项机制全 PASS，7,502 字符设计文档 100/100 通过"
/>

重点剖析上图 6 项真实运行实证：

- **长程规划与渐进披露闭环（项 1–2）**：主代理首先借 opt-in `TodoListMiddleware` 拆解出 5 项规划任务并在交付前全部更新为 `5/5 completed`，同时精准识别 `SkillsMiddleware` 目录中的 `tech-spec-writer` 并按需 `read_file` 加载 `/skills/tech-spec-writer/SKILL.md` 写作规范。
- **低阈值大输出自动驱逐与按需回读（项 3）**：超出 `800` 字符阈值的工具结果（含历史事故日志与长汇总）被 `FilesystemMiddleware` 自动转存为 2 个落盘文件至 `/large_tool_results/call_...`，主代理随后主动发起分段回读（`分段回读=YES`）提取 HTTP 429 指数退避、死信补偿与 60 秒一键回滚教训，未将数千字符噪声灌满主上下文。
- **沙箱安全边界与双子代理闭环（项 4–6）**：主代理与盘点子代理全程无 Shell `execute` 工具且只读种子零篡改；最终生成的 `/outputs/design-spec.md`（`7,502` 字符）经 LangGraph `CompiledSubAgent`（`design_compliance_auditor`）确定性核验，完整命中全部 `5/5` 规范二级标题与全部 `4` 项幂等/脱敏/审计/回滚基线，以 **`100/100`** 收口交付。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_deep_agents.py` 中，5 项默认离线确定性单测全部经 `monkeypatch` 隔离宿主机密钥，在 `tmp_path` 复制的真实工作区种子与真实 `FilesystemBackend(virtual_mode=True)` 上注入 `ScriptedToolChatModel` 验证：

- **沙箱隔离复制与防毁种子守卫**：断言 `prepare_workspace` 完整初始化 `/inputs`、`/skills` 与 `/outputs`，且误传原种子目录时立即抛出 `ValueError`；
- **确定性审查子图双向与防假阳性校验**：直调 `build_compliance_auditor_subgraph`，确认剥离 Markdown 标题行后仅含空章节标题的草稿无法混过基线得分（`passed=False`、`score < 50`），而完整合规文档精准拿下 `100/100`；
- **五大机制全链路闭环**：编排脚本依次触发 `write_todos`、`SkillsMiddleware` 系统提示词注入校验、`read_file("/skills/tech-spec-writer/SKILL.md")`、声明式子代理盘点、`fetch_historical_incident_logs` 自动落盘至真实磁盘文件 `/large_tool_results/call-logs-1`、分段 `read_file(offset=0, limit=15)` 回读、对 `/inputs/**` 与 `/skills/**` 越权写入被拒绝且原文件字节零变化、落盘 `/outputs/design-spec.md` 及 `CompiledSubAgent` 审查通过；
- **黑盒零 Shell 执行工具与 Checkpointer 兼容**：通过模型黑盒尝试调用 `execute` 断言被工具层拒绝，同时验证传入 `InMemorySaver()` 时自动绑定 `thread_id` 无报错运行；
- **CLI 脱敏与脱宿主机路径渲染**：离线验证 `lab-13-deep-agent` 仅输出 `sandbox://.../` 虚拟工作区标识而不泄露宿主机本地绝对路径。

### 生产高频避坑清单

1. **`deepagents 0.7+` 中 `TodoListMiddleware` 已改为 opt-in**：升级至 `0.7+` 后，`create_deep_agent` 默认不再自动挂载 `write_todos`；需要长程规划追踪时务必从 `langchain.agents.middleware` 显式导入 `TodoListMiddleware()` 并传入 `middleware=[...]`。
2. **在 `middleware` 中覆写 `FilesystemMiddleware` 时必须显式带回 `permissions`**：`create_deep_agent` 会按同名就地替换默认 `FilesystemMiddleware`；若只传 `tool_token_limit_before_evict` 而漏传 `permissions=main_perms`，会静默丢失外层 `permissions=` 参数！同样，若启用了大输出落盘，权限表必须显式放行 `/large_tool_results/**` 的读写。
3. **跨平台虚拟路径必须统一以 `/` 开头**：即使在 Windows 宿主机上运行，`FilesystemBackend(virtual_mode=True)`、`FilesystemPermission.paths` 与 `skills=["/skills/"]` 一律使用 POSIX 前导 `/` 路径，严禁混入反斜杠 `\` 或盘符路径。
4. **不要把强合规审查交给同一对话中的主观自检**：把必含章节、PII 脱敏与回滚预案检查封装为纯确定性 LangGraph `CompiledSubAgent` 并输出强类型 `structured_response`，既零 Token 抖动又能精准驱动主代理自动查漏补缺。

---

## 6. 动手挑战任务

1. **自修复闭环实证（初稿故意缺章 → 审查打回 → 自动修补）**：在离线单测与自定义提示词中让主代理首轮故意漏写 `## 5. 风险与回滚清单`，观察 `design_compliance_auditor` 返回 `passed=False` 与精确缺失列表后，主代理如何调用 `edit_file` 原地补齐并复审拿到 `100/100`。
2. **引入审批拦截权限（`FilesystemPermission(mode="interrupt")`）**：为 `build_deep_spec_agent` 挂载 Block 2 公共 `open_checkpointer`，并给 `/outputs/design-spec.md` 的写入增加 `mode="interrupt"` 规则，结合 Lab 11 的 `Command(resume=...)` 实现落盘最终设计文档前的人工放行确认。
3. **扩展第二个领域 Skill（`api-contract-reviewer`）**：在工作区 `/skills/` 下新增第二个 `SKILL.md`（专注 OpenAPI 兼容与错误码规范），验证 `SkillsMiddleware` 按需渐进披露机制如何在多个技能并存时仅加载与当前请求匹配的规范文档。
