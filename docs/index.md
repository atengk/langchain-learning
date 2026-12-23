---
layout: home
markdownStyles: false

hero:
  name: LangChain Learning
  text: 生产级 AI Agent 工程实践指南
  tagline: 面向工程开发者的全栈单仓实战体系。从强契约单智能体与持久状态机出发，渐进覆盖混合检索精排、双传输 MCP 工具桥接、人工介入审批与全链路可观测评测，最终落地端到端多智能体平台 OpsPilot。
  actions:
    - theme: brand
      text: 开始环境准备
      link: /guide/getting-started
    - theme: alt
      text: 环境配置契约
      link: /reference/env-contract
    - theme: alt
      text: GitHub 仓库
      link: https://github.com/atengk/langchain-learning

features:
  - icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>'
    title: 官方三层架构对齐
    details: 自底向上贯通 LangGraph 持久状态机、LangChain v1 create_agent 与中间件栈，以及 Deep Agents 长任务运行时。
  - icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/></svg>'
    title: 16 个独立实验单元 + OpsPilot
    details: 围绕真实工程微场景拆解结构化工具契约、时间旅行、混合检索精排、双传输 MCP、人工介入审批与四维评测，收束至端到端综合实战。
  - icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>'
    title: 源码与文档单一信源
    details: 正文核心代码片段直接关联仓库内经离线测试替身验证的可运行源码，配套深浅双模架构图与脱敏运行实证，杜绝文档漂移。
  - icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>'
    title: 双模存储与凭据安全隔离
    details: 缺省基于 SQLite、Milvus Lite 与内存缓存零 Docker 本地闭环运行，配置环境配置契约即可无缝切换外部生产中间件并执行凭据脱敏。
---

<HomeCurriculum />
