---
title: Lab 04 · StateGraph 编排、Command 路由与循环熔断
sidebarTitle: Lab 04 · StateGraph 与路由
order: 4
description: 基于 LangGraph 1.3 StateGraph、operator.add Reducer、条件边与 Command(goto, update) 构建自动化 PR 变更审查与分级修复状态机，实证循环熔断防失控。
---

# Lab 04 · StateGraph 编排、Command 路由与循环熔断

## 1. 业务场景与交付目标

研发团队引入 AI 自动审查 Pull Request（PR）并尝试自动生成修复补丁时，如果仅靠单轮提示词或手写 `while` 循环把审查与修复搅在一起，上线后会立刻遇到三类典型工程失控：其一，静态安全规则与大模型审查混杂，连明显的 SQL 拼接或缺失超时都要反复烧 Token；其二，每轮修复后若直接覆写状态列表，历史检出记录与审计轨迹全部蒸发，事后无法复盘每一轮改了什么；其三，面对受限于旧版 SDK 或权限红线而**无法自动修复**的顽固高危漏洞，模型往往会在“审查驳回 → 打补丁 → 再次驳回”之间陷入无限死循环。

本实验单元（`lab-04-stategraph-routing`）围绕**自动化 PR 变更审查与分级修复**微场景，交付一条可直接运行的 **LangGraph 1.3 `StateGraph` 状态机**：

- **覆写字段与累加 Reducer 明确分工**：使用默认覆写字段保存当前最新 Diff 与实时未解缺陷（`active_findings`），同时用 `Annotated[list[...], operator.add]` 跨节点、跨修复轮次持续累积 `findings` 与 `audit_log` 完整审计链；
- **条件边与 `Command` 混合路由**：确定性静态扫描后由 `add_conditional_edges` 声明式决定是否进入安全门禁节点；大模型审查节点则返回 `Command[Literal["auto_fixer", "approve_pr", "escalate_pr"]]`，单次返回原子完成状态更新与动态跳转；
- **硬性安全门禁与 `max_revisions` 循环熔断**：只要静态扫描仍有未解缺陷，绝不允许模型盲目放行；当自动修复轮次触达上限且隐患未清零时，确定性触发循环熔断并转入 `escalate_pr` 升级人工审批；
- **全离线确定性回归与真网复现**：通过公开接缝 `build_pr_review_graph` / `run_pr_review` 注入**离线测试替身（Offline Test Double）**覆盖全部 3 条路径，并提供 `lab-04-pr-review` Rich CLI 一键实跑阿里云百炼。

### 一键运行命令

```bash
# 1. 运行离线确定性回归测试（无需 API Key 与外网，CI 必过门禁）
uv run pytest labs/lab-04-stategraph-routing -v

# 2. 真实百炼实跑：无隐患 PR 经条件边直通审查并 0 轮修复直接通过
uv run lab-04-pr-review --scenario clean --tier fast

# 3. 真实百炼实跑：检出 SQL 注入与缺超时 -> 安全门禁 -> Command 自动修复 -> 复审通过
uv run lab-04-pr-review --scenario autofix --max-revisions 2 --tier fast

# 4. 真实百炼实跑：旧版财务导出裸 SQL 顽固红线历经 2 轮修复触达上限，触发循环熔断
uv run lab-04-pr-review --scenario circuit-break --max-revisions 2 --tier fast

# 5. 执行阿里云百炼 qwen3.8-flash 三场景真网端到端冒烟测试
uv run pytest labs/lab-04-stategraph-routing -m live -v
```

---

## 2. 核心架构图与机制精讲

本实验用同一张状态机清晰对比 LangGraph 1.3 中**条件边（`add_conditional_edges`）**与 **`Command(goto, update)`** 的适用边界，并把循环熔断器锚定在审查决策关口：

```mermaid
flowchart TB
    Start(["START"]) --> Scan["1. static_scanner<br/>确定性静态规则扫描（0 模型成本）"]
    Scan -->|"条件边：security_flagged = True"| Sec["2. security_auditor<br/>高危安全门禁与整改约束"]
    Scan -->|"条件边：security_flagged = False"| Rev["3. llm_reviewer<br/>结构化审查 + Command 路由与熔断"]
    Sec --> Rev
    Rev -->|"Command: goto = approve_pr"| Approve["approve_pr<br/>批准自动合并"]
    Rev -->|"Command: goto = auto_fixer<br/>(revision_count < max_revisions)"| Fix["4. auto_fixer<br/>生成修复补丁并递增轮次"]
    Rev -->|"Command: goto = escalate_pr<br/>(触达上限触发循环熔断)"| Esc["escalate_pr<br/>升级人工安全审批"]
    Fix -->|"回环复审"| Scan
    Approve --> EndNode(["END"])
    Esc --> EndNode
```

### 条件边 vs `Command` 与状态更新分工对照

| 机制维度 | `add_conditional_edges`（声明式条件边） | `Command(goto, update)`（原子命令路由） | 本实验落位与工程理由 |
| :--- | :--- | :--- | :--- |
| **状态更新能力** | 仅只读 `state` 计算目标节点，无法附带状态写入 | 单次返回同时原子完成 `update` 写状态与 `goto` 跳转 | `static_scanner` 已写完状态再纯按布尔位分流；`llm_reviewer` 需同时落盘 `reviewer_rationale`、`circuit_broken` 与路由去向 |
| **拓扑可读性** | 构图期在 `builder` 集中声明目标映射表 | 依赖返回类型注解 `Command[Literal["a", "b"]]` 向图编译器声明目标集合 | 缺少 `Literal[...]` 注解会导致 `draw_mermaid()` 丢失动态边，因此必须显式标注全部目标节点 |
| **循环安全防线** | 依赖外部 `recursion_limit` 硬中断（会直接抛异常） | 可在节点内部检查 `revision_count >= max_revisions` 优雅熔断至终态节点 | 业务级熔断转入 `escalate_pr` 生成完整审计单，比依赖底层 `GraphRecursionError` 崩盘更适合生产 |

---

## 3. 单一信源分步实现

> 以下核心源码均由 VitePress 构建期从通过 `pytest` 校验的真实 Python 工程切片直引，确保正文与源码零漂移。

### 步骤 1：定义状态契约与 `operator.add` 累加 Reducer

在 `PRReviewState` 中刻意将“当前未解缺陷快照（`active_findings`，默认覆写）”与“全流程历史发现和审计日志（`findings`、`audit_log`，`operator.add` 累加）”拆开——这样自动修复清零缺陷进入终态后，审计报表仍能完整回溯第 1 轮曾拦截过哪些高危问题：

<<< @/../labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/schemas.py#pr-review-schemas{python}[labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/schemas.py]

### 步骤 2：构建零模型消耗的确定性静态扫描与受保护契约规则

`scan_diff_rules` 先过滤统一 Diff 中的删除行（`-`），仅检查变更后实际生效的代码，避免自动修复输出统一 Diff 时被旧删除行误报；同时对 `services/finance_export.py` 受保护模块落实 CODEOWNERS 契约锁，既拦住裸 SQL 导出（`SEC-RAW-EXPORT`），也防止大模型通过“虚构不存在的安全方法”绕过安全扫描：

<<< @/../labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/graph.py#static-rules{python}[labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/graph.py]

### 步骤 3：实现条件边节点、安全门禁与双终态收敛节点

`static_scanner` 与 `_route_after_scan` 配合实现声明式分支：当某轮扫描命中高危/严重安全规则时进入 `security_auditor` 下发整改基线，而在自动修复清零后的复审轮次则直接跳过安全门禁直通 `llm_reviewer`：

<<< @/../labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/graph.py#graph-nodes{python}[labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/graph.py]

### 步骤 4：组装 `StateGraph`、`Command` 熔断决策与公开运行入口

`build_pr_review_graph` 在构图阶段一次性绑定 `ReviewerDecision` 与 `FixPatch` 结构化输出链路（避免每轮节点重复绑定，且天然兼容离线测试替身的共享游标）；`llm_reviewer` 返回精确注解的 `Command[Literal["auto_fixer", "approve_pr", "escalate_pr"]]`，并在存在未解缺陷时强制执行防误放行门禁与 `max_revisions` 循环熔断：

<<< @/../labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/graph.py#build-graph{python}[labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/graph.py]

顶层公开接缝 `run_pr_review` 负责初始化状态、按 `max_revisions` 动态抬高底层 `recursion_limit`（确保业务熔断优先触发）并收口为强类型 `PRReviewReport`：

<<< @/../labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/graph.py#run-review{python}[labs/lab-04-stategraph-routing/src/lab_04_stategraph_routing/graph.py]

---

## 4. 真实运行与双模视觉实证

以下两组实跑终端图均由 `capture.py` 真实调用阿里云百炼 `qwen3.8-flash` 产出，并经**视觉资产流水线（Visual Asset Pipeline）**脱敏渲染为浅/暗双模 2x 无损 WebP（可切换站点右上角主题按钮实时对比）。

### 实证 1：高危可修复 PR 的分级审查与自动修复闭环（`autofix`）

<VpImage
  light="/images/lab-04/pr-review-autofix-light.webp"
  dark="/images/lab-04/pr-review-autofix-dark.webp"
  alt="Lab 04 autofix 场景真实运行终端图：SQL 注入与超时缺陷经安全审计、Command 自动修复后复审通过"
  caption="实跑 autofix 场景（PR-418）：第 1 轮走安全门禁分支并由 Command 跳转 auto_fixer 修复，第 2 轮零告警跳过安全门禁直通 approve_pr"
/>

重点剖析上图中的 3 处关键状态机实证：

1. **条件边双分支切换**：第 1 轮 `static_scanner` 检出 `SEC-SQLI(high)` 与 `QUAL-TIMEOUT(medium)`，条件边将其路由至 `security_auditor`；第 1 轮修复回环后，第 2 轮 `static_scanner` 检出 0 项，条件边直接跳过 `security_auditor` 进入 `llm_reviewer`。
2. **`Command` 原子状态+路由更新**：步序 3 与步序 6 均由 `llm_reviewer` 通过 `Command(update=..., goto=...)` 单步完成日志追加与动态跳转（分别去往 `auto_fixer` 与 `approve_pr`）。
3. **覆写字段与累加 Reducer 对比**：表头清晰显示 `findings Reducer 共 3 条，终态剩余 0 条`——说明 `active_findings` 已随第 2 轮清零，而 `findings` 借助 `operator.add` 完整保留了第 1 轮全部审计证据。

### 实证 2：顽固高危漏洞触达修复上限触发循环熔断（`circuit-break`）

<VpImage
  light="/images/lab-04/pr-review-circuit-break-light.webp"
  dark="/images/lab-04/pr-review-circuit-break-dark.webp"
  alt="Lab 04 circuit-break 场景真实运行终端图：旧版裸 SQL 导出漏洞历经 2 轮自动修复未消除，触发循环熔断转人工审批"
  caption="实跑 circuit-break 场景（PR-429）：历经 2/2 轮自动修复后仍存在 SEC-RAW-EXPORT 高危缺陷，第 3 轮触发循环熔断转入 escalate_pr"
/>

重点剖析熔断闭环：

- 面对受旧版 SDK 约束无法直接参数化的 `PR-429`，`auto_fixer` 遵守依赖约束未擅自引入未安装第三方包，因此第 1、2、3 轮静态扫描均持续命中 `SEC-RAW-EXPORT(critical)` 并累加为 6 条 `findings` 记录；
- 当进入第 3 轮审查时，`revision_count` 已达到 `max_revisions=2`，`llm_reviewer` 立即触发业务级循环熔断（步序 11：`达到修复上限 2 次，触发循环熔断 -> escalate_pr`），以 `ESCALATED` 终态优雅收口并生成完整人工安全审批单，彻底杜绝无限自旋。

---

## 5. 离线回归测试与生产避坑

### 离线测试替身验证策略

在 `tests/test_pr_review_graph.py` 中，全部 5 项默认离线单测均直接面向最高公开接缝 `run_pr_review` 与 `build_pr_review_graph`，通过注入 `ScriptedToolChatModel` 序列化 `ReviewerDecision` 与 `FixPatch` JSON 实现 100% 零网络确定性校验：

- **路径与分支覆盖**：验证 `clean` 跳过 `security_auditor`、`autofix` 完整闭环并跨轮累加 `findings`、`circuit-break` 在第 `max_revisions` 次修复后精准触发 `circuit_broken=True`；
- **图拓扑导出断言**：验证 `graph.get_graph().draw_mermaid()` 包含 `Command[Literal[...]]` 声明的全部 6 个节点，防止漏写类型注解破坏可视化与静态校验；
- **防模型误放行护栏测试**：专门构造存在未解静态缺陷但离线模型返回 `action="approve"` 的对抗用例，验证确定性安全门禁强制拦截误放行。

### 生产高频避坑清单

1. **忽略统一 Diff 删除行（`-`）导致修复死循环**：`auto_fixer` 输出标准统一 Diff 时，旧漏洞代码常以 `-` 开头保留在补丁上下文中；静态扫描规则若直接全文正则匹配，会把已删除的旧代码反复判为未修复，必须先剔除 `-` 删除行再做规则扫描。
2. **仅靠 `recursion_limit` 防死循环**：LangGraph 默认 `recursion_limit=25` 在超步时会直接抛出 `GraphRecursionError` 异常并丢失优雅终态；生产环境应在业务状态中显式维护 `revision_count` 与 `max_revisions`，在决策节点内熔断转入降级/人工终态，同时将 `recursion_limit` 设得略高于业务最大步数。
3. **节点内重复调用 `with_structured_output()`**：在循环节点内部每次执行都重新绑定结构化输出不仅徒增开销，还会重置无状态包装器；应在构图函数 `build_pr_review_graph` 内一次性绑定并复用。
4. **缺少受保护模块的确定性契约守卫**：真实运行中大模型可能为“迎合静态规则”而虚构不存在的 SDK 方法（如把 `query_raw` 改成并不存在的 `query_safe`）；对高危模块必须结合 `target_file` 与白名单契约做确定性拦截，不能仅依赖 LLM 自觉遵守提示词。

---

## 6. 动手挑战任务

1. **新增自定义静态规则与分级路由**：在 `scan_diff_rules` 中增加一条 `SEC-HARDCODED-TOKEN`（检测虚构占位密码赋值模式）规则，并在 `llm_reviewer` 中为 `critical` 级别增加“允许仅修复 1 次即升级”的差异化上限策略，补充对应离线单测验证。
2. **接入双档模型分工（`fast` 审查 + `smart` 修复）**：扩展 `build_pr_review_graph` 支持分别注入 `reviewer_model`（默认 `fast` 档位）与 `fixer_model`（默认 `smart` 档位），思考如何避免在离线单测中破坏现有的单 `model` 注入兼容性。
3. **导出状态机原生 Mermaid 拓扑**：编写一段极简脚本调用 `build_pr_review_graph(model=ScriptedToolChatModel.from_messages([])).get_graph().draw_mermaid()`，对比去掉 `llm_reviewer` 返回类型注解 `Command[Literal[...]]` 前后的导出差异，体会 LangGraph 如何借助静态类型反射推导动态边。
