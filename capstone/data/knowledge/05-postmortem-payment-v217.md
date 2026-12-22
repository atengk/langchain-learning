---
doc_id: pm-payment-v217
doc_type: postmortem
service: payment-gateway
severity: P0
version: v2.17
title: 历史复盘 PM-PAY-2026-01：payment-gateway 连接未释放引发 P0 延迟风暴
---

# 历史复盘 PM-PAY-2026-01：payment-gateway 连接池泄漏

## 事件经过与根因

`payment-gateway` 在上线 `v2.17.2` 后 12 分钟内，数据库连接池活跃数打满并抛出大量 `ERR_PG_POOL_EXHAUSTED`，P99 延迟飙升至 `2100ms`。根因是新版本异常分支缺少连接归还逻辑。

## 关键经验与处置教训

- **禁止盲目扩容替代回滚**：当时值班初期尝试扩容副本，结果加剧了数据库总连接竞争；最终通过 `rollback_release` 迅速回滚至上一个稳定版本 `v2.17.1`，2 分钟内即恢复 `healthy`。
- **固化回滚优先级**：凡支付网关在发版窗口内出现 `ERR_PG_POOL_EXHAUSTED` 伴随 P99 超阈值，应急方案首选 `rollback_release` 回滚稳定版本，并在执行后通过遥测复验确认错误率清零。
