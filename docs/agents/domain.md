# 领域文档约定（Domain Docs）

本仓库采用 **single-context（单上下文）** 领域文档布局。本文件规范工程技能在探索代码库、编写规格或拆解任务时如何读取并遵循领域文档。

## 探索代码库前先阅读

- 仓库根目录的 **`CONTEXT.md`**：定义全仓统一的规范术语表（如**实验单元（Lab）**、**综合实战（Capstone）**、**模型工厂（Model Factory）**、**存储工厂（Storage Factory）**、**离线测试替身（Offline Test Double）**、**视觉资产流水线（Visual Asset Pipeline）**、**文档底座（Doc Site）**、**环境配置契约（Env Contract）**）及明确禁用词。
- 仓库根目录的 **`CONTEXT-MAP.md`**（仅当存在多上下文映射时）：指向各子上下文独立的 `CONTEXT.md`，阅读与当前议题相关的上下文术语表。
- **`docs/adr/`**：阅读触及当前改动区域的架构决策记录（ADR），例如 `docs/adr/0001-model-storage-factory-and-fallback-contract.md`。

若上述某个文件尚未创建，**静默继续即可**，不要将其缺失上报为阻塞，也不要预先主动生成空壳文件。当团队在实际推进中敲定新术语或新架构决策时，再由 `/domain-modeling`（或经由 `/grill-with-docs`、`/improve-codebase-architecture`）按需增量沉淀。

## 当前目录布局

本仓库为 single-context 布局：

```text
/
├── CONTEXT.md
├── docs/
│   ├── adr/
│   │   └── 0001-model-storage-factory-and-fallback-contract.md
│   └── agents/
│       ├── domain.md
│       ├── issue-tracker.md
│       └── triage-labels.md
├── packages/shared/
├── labs/
└── capstone/
```

（说明：仅当仓库演进为包含多个独立业务边界的 multi-context 架构且根目录存在 `CONTEXT-MAP.md` 时，才会在对应模块下分置独立 `CONTEXT.md` 与 `docs/adr/`。）

## 严格使用术语表词汇

当输出内容涉及领域概念（包括 Issue 标题、规格说明、重构方案、排查假设或测试命名）时，必须严格使用 `CONTEXT.md` 中定义的规范术语，禁止漂移到术语表明确规避（`_Avoid_`）的同义词。

若所需的领域概念尚未收录于 `CONTEXT.md`，这通常意味着两件事：要么你正在引入项目并不使用的自造词汇（需重新审视），要么术语表确实存在缺口（请记录下来，交由 `/domain-modeling` 补齐）。

## 显式标注 ADR 冲突

如果你的方案或改动建议与既有 ADR 存在冲突，必须显式指出冲突原因，严禁静默覆盖既有决策：

> _与 ADR-0001（模型工厂、存储工厂与环境变量回退契约）冲突，但值得重新讨论，因为……_
