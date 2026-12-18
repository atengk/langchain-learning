---
title: 视觉资产流水线原型评审页
hidden: true
description: 临时原型验证页（下划线命名自动排除出正式侧边栏），用于同屏验证 Mermaid、draw.io 双模图与 CLI 双模终端图在 VitePress Zenith 下的视觉效果。
---

# 视觉资产流水线原型验证页

> 本页为 Issue #8 原型验收专用临时页面（文件名以下划线开头，自动排除出左侧导航栏）。

## 1. 原生 Mermaid 轻量流程图（适合 ≤ 12 节点时序/状态流转）

```mermaid
sequenceDiagram
    actor User as 工程师
    participant Agent as create_agent (LangChain 1.7)
    participant Tool as lookup_ticket (@tool)
    participant Model as Model Factory (百炼)

    User->>Agent: 提交故障工单 INC-2026-0842
    Agent->>Model: 推理规划 (qwen3.8-flash)
    Model-->>Agent: ToolCall(lookup_ticket)
    Agent->>Tool: 参数校验并查询工单状态
    Tool-->>Agent: 返回服务指标与变更记录
    Agent->>Model: 汇总生成 response_format JSON
    Model-->>User: 返回强类型分诊结论与审批建议
```

## 2. draw.io 分层架构双模图（2x 无损 WebP · 跨平台像素级一致）

<VpImage
  light="/images/prototype/agent-arch-light.webp"
  dark="/images/prototype/agent-arch-dark.webp"
  alt="LangChain Agent 四层分层架构双模图"
  caption="draw.io 单源离线双模导出（复杂四层泳道分层架构，支持灯箱 1:1 缩放与复制 PNG）"
/>

## 3. CLI 终端实跑双模图对比（变体 A macOS 窗框 vs 变体 B 极简卡片）

<VpImage
  light="/images/prototype/cli-macos-light.webp"
  dark="/images/prototype/cli-macos-dark.webp"
  alt="CLI 终端实跑双模图 - 变体 A macOS 窗框风"
  caption="变体 A：macOS 三色圆点窗框风（2x 无损 WebP · 中英像素齐平 · 前置脱敏）"
/>

<VpImage
  light="/images/prototype/cli-minimal-light.webp"
  dark="/images/prototype/cli-minimal-dark.webp"
  alt="CLI 终端实跑双模图 - 变体 B 极简文档卡片风"
  caption="变体 B：极简文档卡片风（扁平边框 + 状态徽章 · 2x 无损 WebP）"
/>
