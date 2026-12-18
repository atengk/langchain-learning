# 分诊标签映射（Triage Labels）

工程技能在流转过程中使用 5 个标准分诊角色（Canonical Triage Roles）。本文件用于将这些标准角色映射为本仓库问题追踪器中实际使用的标签名称。

| mattpocock/skills 标准角色 | 本仓库追踪器标签（Label in our tracker） | 含义说明 |
| -------------------------- | ---------------------------------------- | ------------------------------------------ |
| `needs-triage`             | `needs-triage`                           | 需要维护者评估并完成初始分诊               |
| `needs-info`               | `needs-info`                             | 等待提交者补充必要上下文或复现信息         |
| `ready-for-agent`          | `ready-for-agent`                        | 需求与边界已明确，可交由后台 Agent 自动实现 |
| `ready-for-human`          | `ready-for-human`                        | 需要由人类开发者亲自设计或实现             |
| `wontfix`                  | `wontfix`                                | 暂不处理或超出当前仓库范围，不予推进       |

当技能提及某个分诊角色（例如“打上 `ready-for-agent` 标签”或“应用等待补充信息标签”）时，统一使用上表“本仓库追踪器标签”列对应的实际标签名。

如需切换至自定义标签体系，直接修改上表中的“本仓库追踪器标签”列即可。
