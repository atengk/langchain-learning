"""Lab 03 声明式百工具 Ops 平台目录（8 运维域 × 12 工具 = 96 个双语工具）。

通过声明式规格表统一生成强契约 `StructuredTool` 实例，确保每个工具自带所属域、最低角色、
风险等级与中英双语描述，兼顾工具检索召回质量与三层 RBAC 权限校验。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field, create_model

from lab_03_dynamic_tools_routing.schemas import ROLE_LEVEL, OpsRole, OpsToolSpec

# 每域 12 工具：前 4 个 viewer（只读）、中 4 个 sre（排障/受控变更）、后 4 个 admin（高危写操作）
_DOMAIN_DEFINITIONS: dict[str, list[tuple[str, OpsRole, str, str, str, str, dict[str, Any]]]] = {
    "k8s": [
        (
            "k8s_get_pod_status",
            "viewer",
            "read",
            "查询 Kubernetes 集群中指定微服务的 Pod 状态、重启次数与节点分布 (get k8s pod status)",
            "service_name",
            "目标微服务名称，例如 payment-gateway",
            {
                "cluster": "prod-k8s-east",
                "ready_pods": "3/4",
                "crashloop_pods": ["payment-gateway-7c9f8b-x4k2p"],
                "restart_count_1h": 6,
                "last_reason": "OOMKilled (exit 137)",
            },
        ),
        (
            "k8s_get_pod_logs",
            "viewer",
            "read",
            "获取 Kubernetes Pod 最近运行日志与 OOM 内存溢出堆栈 (fetch k8s pod logs oom)",
            "service_name",
            "目标微服务名称",
            {
                "pod": "payment-gateway-7c9f8b-x4k2p",
                "tail_lines": [
                    "ERROR HikariPool-1 - Connection is not available after 3000ms",
                    "WARN  JVM Heap usage 96.4% (1974Mi / 2048Mi), triggering OOMKilled",
                ],
            },
        ),
        (
            "k8s_get_node_metrics",
            "viewer",
            "read",
            "查看 Kubernetes 节点 CPU 与内存水位指标 (k8s node cpu memory metrics)",
            "cluster",
            "集群名称",
            {"nodes": 12, "avg_cpu_pct": 61.2, "max_mem_node": "node-east-07 (92%)"},
        ),
        (
            "k8s_list_ingress_routes",
            "viewer",
            "read",
            "列出集群 Ingress 路由与域名转发规则 (list k8s ingress routes)",
            "namespace",
            "命名空间名称",
            {
                "routes": [
                    "/api/v2/payments -> payment-gateway:8080",
                    "/api/v2/orders -> order-service:8080",
                ]
            },
        ),
        (
            "k8s_restart_deployment",
            "sre",
            "change",
            "对指定 Kubernetes Deployment 执行滚动重启恢复异常实例 (restart k8s deployment)",
            "service_name",
            "目标微服务名称",
            {
                "action": "rollout_restart_triggered",
                "strategy": "RollingUpdate",
                "max_unavailable": 1,
            },
        ),
        (
            "k8s_check_hpa_events",
            "sre",
            "change",
            "排查 Kubernetes HPA 弹性伸缩事件与副本受限原因 (inspect k8s hpa scaling events)",
            "service_name",
            "目标微服务名称",
            {"current_replicas": 4, "max_replicas": 4, "warning": "已触达 HPA 最大副本上限"},
        ),
        (
            "k8s_cordon_node",
            "sre",
            "change",
            "将异常节点标记为不可调度防止新 Pod 落入故障机 (cordon k8s worker node)",
            "node_name",
            "目标节点名称",
            {"node": "node-east-07", "schedulable": False},
        ),
        (
            "k8s_dump_thread_stack",
            "sre",
            "change",
            "抓取容器进程线程堆栈用于分析死锁或高延迟 (capture k8s pod thread dump)",
            "pod_name",
            "目标 Pod 名称",
            {"blocked_threads": 28, "hot_lock": "com.zaxxer.hikari.pool.HikariPool.getConnection"},
        ),
        (
            "k8s_scale_prod_replicas",
            "admin",
            "high",
            "高危写操作：直接调整生产 Kubernetes Deployment 副本数 (admin scale k8s prod replicas)",
            "service_name",
            "目标微服务名称",
            {"scaled_to": 12, "approval_ticket": "CHG-ADMIN-AUTO"},
        ),
        (
            "k8s_delete_namespace",
            "admin",
            "high",
            "高危写操作：删除整个 Kubernetes 命名空间及其工作负载 (admin delete k8s namespace)",
            "namespace",
            "目标命名空间",
            {"deleted": True, "warning": "不可逆高危操作"},
        ),
        (
            "k8s_update_cluster_rbac",
            "admin",
            "high",
            "高危写操作：变更集群 ClusterRoleBinding 权限绑定 (admin update k8s rbac)",
            "subject",
            "授权主体名称",
            {"updated_binding": "cluster-ops-binding"},
        ),
        (
            "k8s_drain_prod_cluster",
            "admin",
            "high",
            "高危写操作：驱逐生产集群节点上的全部容器负载 (admin drain k8s prod cluster)",
            "cluster",
            "目标生产集群",
            {"evicted_pods": 42},
        ),
    ],
    "database": [
        (
            "db_get_pool_status",
            "viewer",
            "read",
            "查询数据库连接池活跃数、等待队列与最大上限 (query database connection pool status)",
            "service_name",
            "使用数据库的微服务名",
            {
                "db_instance": "pg-prod-payment-01",
                "active_connections": 98,
                "max_connections": 100,
                "waiting_threads": 34,
                "status": "SATURATED",
            },
        ),
        (
            "db_get_slow_queries",
            "viewer",
            "read",
            "汇总数据库近期慢查询 SQL、平均耗时与全表扫描告警 (database slow query summary)",
            "db_instance",
            "数据库实例名称",
            {
                "top_slow_sql": [
                    {
                        "fingerprint": (
                            "SELECT * FROM payment_ledger WHERE merchant_id = ? "
                            "ORDER BY created_at DESC"
                        ),
                        "avg_ms": 2840,
                        "calls_15m": 412,
                        "missing_index": "idx_payment_ledger_merchant_created",
                    }
                ]
            },
        ),
        (
            "db_check_replication_lag",
            "viewer",
            "read",
            "检查数据库主从复制延迟秒数与只读副本健康度 (database replication lag)",
            "db_instance",
            "数据库实例名称",
            {"primary": "pg-prod-payment-01", "replica_lag_ms": 185, "healthy": True},
        ),
        (
            "db_get_table_bloat",
            "viewer",
            "read",
            "查看核心业务表膨胀率与死元组占比统计 (database table bloat stats)",
            "table_name",
            "数据表名称",
            {"table": "payment_ledger", "dead_tuple_pct": 14.2, "size_gb": 128.4},
        ),
        (
            "db_analyze_query_plan",
            "sre",
            "change",
            "对目标业务 SQL 执行只读 EXPLAIN 执行计划诊断索引缺失 (explain database query plan)",
            "table_name",
            "涉及核心表名",
            {
                "scan_type": "Seq Scan",
                "estimated_rows": 4200000,
                "suggested_index": "btree(merchant_id, created_at)",
            },
        ),
        (
            "db_kill_idle_sessions",
            "sre",
            "change",
            "清理长时间空闲事务连接释放数据库连接池槽位 (kill idle in transaction db sessions)",
            "db_instance",
            "数据库实例名称",
            {"terminated_sessions": 19, "freed_pool_pct": 19.0},
        ),
        (
            "db_check_switchover_readiness",
            "sre",
            "change",
            "检查主备数据库切换前置健康条件与 WAL 同步位点 (check db switchover readiness)",
            "db_instance",
            "数据库实例名称",
            {"ready": True, "wal_gap_bytes": 4096},
        ),
        (
            "db_flush_plan_cache",
            "sre",
            "change",
            "刷新数据库异常执行计划缓存缓解参数嗅探退化 (flush db query plan cache)",
            "db_instance",
            "数据库实例名称",
            {"flushed": True},
        ),
        (
            "db_alter_max_connections",
            "admin",
            "high",
            "高危写操作：直接修改生产库 max_connections 并重载 (admin alter db max connections)",
            "db_instance",
            "数据库实例名称",
            {"new_max_connections": 300, "requires_restart": True},
        ),
        (
            "db_promote_standby_primary",
            "admin",
            "high",
            "高危写操作：强制提升备库为新主库执行主备切换 (admin promote db standby primary)",
            "db_instance",
            "备库实例名称",
            {"promoted": True},
        ),
        (
            "db_truncate_archive_partition",
            "admin",
            "high",
            "高危写操作：清空历史归档表分区释放磁盘空间 (admin truncate db archive partition)",
            "table_name",
            "分区表名称",
            {"truncated_gb": 45.0},
        ),
        (
            "db_rotate_master_password",
            "admin",
            "high",
            "高危写操作：强制轮换生产数据库超级管理员凭据 (admin rotate db master password)",
            "db_instance",
            "数据库实例名称",
            {"rotated": True},
        ),
    ],
    "observability": [
        (
            "obs_query_service_latency",
            "viewer",
            "read",
            "查询微服务近 30 分钟 P50/P95/P99 响应延迟 (observability query service p99 latency)",
            "service_name",
            "目标微服务名称",
            {
                "service": "payment-gateway",
                "p50_ms": 140,
                "p95_ms": 1820,
                "p99_ms": 4760,
                "baseline_p99_ms": 220,
            },
        ),
        (
            "obs_list_active_alerts",
            "viewer",
            "read",
            "列出当前触发中的线上监控告警列表与告警级别 (list active observability alerts)",
            "service_name",
            "微服务或 all",
            {
                "active_alerts": [
                    {"id": "ALT-901", "severity": "P1", "title": "payment-gateway P99 > 4s"},
                    {
                        "id": "ALT-902",
                        "severity": "P1",
                        "title": "pg-prod-payment-01 连接池使用率 98%",
                    },
                ]
            },
        ),
        (
            "obs_get_error_rate",
            "viewer",
            "read",
            "查看微服务 5xx 错误率与异常状态码分布 (query service 5xx error rate)",
            "service_name",
            "目标微服务名称",
            {
                "service": "payment-gateway",
                "error_5xx_pct": 12.8,
                "top_code": "504 Gateway Timeout",
            },
        ),
        (
            "obs_search_trace_spans",
            "viewer",
            "read",
            "按服务名检索慢调用分布式链路 Trace 关键耗时 Span (search slow trace spans)",
            "service_name",
            "目标微服务名称",
            {
                "slowest_span": "postgres.query payment_ledger (2890ms)",
                "trace_id": "tr-20261222-991a",
            },
        ),
        (
            "obs_silence_alert_rule",
            "sre",
            "change",
            "在变更窗口内临时静默指定非核心告警规则 (silence observability alert rule)",
            "alert_id",
            "告警规则 ID",
            {"silenced_minutes": 30},
        ),
        (
            "obs_create_dashboard_snapshot",
            "sre",
            "change",
            "生成故障复盘监控大盘时间区间快照链接 (create monitoring dashboard snapshot)",
            "service_name",
            "目标微服务名称",
            {"snapshot_id": "snap-20261222-01"},
        ),
        (
            "obs_export_incident_logs",
            "sre",
            "change",
            "打包导出指定时间窗的故障错误日志摘要 (export incident error logs)",
            "service_name",
            "目标微服务名称",
            {"exported_lines": 500},
        ),
        (
            "obs_toggle_debug_sampling",
            "sre",
            "change",
            "临时提升分布式链路追踪采样率定位偶发超时 (increase trace debug sampling)",
            "service_name",
            "目标微服务名称",
            {"sampling_rate": 0.25},
        ),
        (
            "obs_delete_retention_policy",
            "admin",
            "high",
            "高危写操作：删除监控指标长期保留策略 (admin delete metrics retention policy)",
            "policy_name",
            "保留策略名称",
            {"deleted": True},
        ),
        (
            "obs_purge_metrics_index",
            "admin",
            "high",
            "高危写操作：清空生产时序指标存储索引 (admin purge observability metrics index)",
            "index_name",
            "索引名称",
            {"purged": True},
        ),
        (
            "obs_edit_slo_threshold",
            "admin",
            "high",
            "高危写操作：修改服务 SLO 错误预算熔断阈值 (admin edit service slo threshold)",
            "service_name",
            "目标微服务名称",
            {"new_slo": "99.9%"},
        ),
        (
            "obs_disable_alert_webhook",
            "admin",
            "high",
            "高危写操作：关闭生产值班告警通知 Webhook 通道 (admin disable alert webhook)",
            "channel_name",
            "通知通道名称",
            {"disabled": True},
        ),
    ],
    "cicd": [
        (
            "cicd_list_recent_releases",
            "viewer",
            "read",
            "查询微服务最近生产发布版本号、发布时间与变更摘要 (list recent cicd releases)",
            "service_name",
            "目标微服务名称",
            {
                "latest_release": {
                    "version": "v2.4.1",
                    "deployed_at": "2026-12-22T07:10:00+08:00",
                    "summary": "新增商户账单明细查询接口（未同步创建复合索引）",
                    "rollback_version": "v2.4.0",
                }
            },
        ),
        (
            "cicd_get_pipeline_status",
            "viewer",
            "read",
            "查看持续集成构建流水线当前运行阶段与结果 (get cicd pipeline status)",
            "repo_name",
            "代码仓库名称",
            {"status": "PASSED", "commit": "a18c90f"},
        ),
        (
            "cicd_inspect_artifact_digest",
            "viewer",
            "read",
            "核验生产容器镜像制品摘要与签名校验状态 (inspect container artifact digest)",
            "image_tag",
            "镜像标签",
            {"verified": True, "digest": "sha256:9f82b1c4"},
        ),
        (
            "cicd_view_canary_split",
            "viewer",
            "read",
            "查看灰度金丝雀发布的流量权重比例 (view canary traffic split)",
            "service_name",
            "目标微服务名称",
            {"stable_pct": 80, "canary_pct": 20},
        ),
        (
            "cicd_trigger_canary_rollback",
            "sre",
            "change",
            "将异常金丝雀灰度版本回退至上一个稳定版本 (rollback canary release)",
            "service_name",
            "目标微服务名称",
            {"rolled_back_to": "v2.4.0", "status": "IN_PROGRESS"},
        ),
        (
            "cicd_pause_rollout",
            "sre",
            "change",
            "暂停正在推进的渐进式发布防止故障面扩大 (pause deployment rollout)",
            "service_name",
            "目标微服务名称",
            {"paused": True},
        ),
        (
            "cicd_rerun_flaky_build",
            "sre",
            "change",
            "重跑偶发网络抖动失败的 CI 构建任务 (rerun failed ci pipeline)",
            "pipeline_id",
            "流水线编号",
            {"restarted": True},
        ),
        (
            "cicd_verify_helm_diff",
            "sre",
            "change",
            "预览目标版本与线上 Helm 部署清单的配置差异 (preview helm release diff)",
            "service_name",
            "目标微服务名称",
            {"changed_keys": ["resources.limits.memory", "db.pool.maxSize"]},
        ),
        (
            "cicd_promote_prod_release",
            "admin",
            "high",
            "高危写操作：直接将制品全量推入生产环境 (admin promote full prod release)",
            "service_name",
            "目标微服务名称",
            {"promoted": True},
        ),
        (
            "cicd_delete_release_tag",
            "admin",
            "high",
            "高危写操作：删除历史生产发布标签与回滚制品 (admin delete release tag)",
            "release_tag",
            "发布版本号",
            {"deleted": True},
        ),
        (
            "cicd_override_deploy_freeze",
            "admin",
            "high",
            "高危写操作：强行解除大促或封网期发布冻结门禁 (admin override deploy freeze)",
            "reason",
            "解除封网理由",
            {"freeze_overridden": True},
        ),
        (
            "cicd_rotate_runner_token",
            "admin",
            "high",
            "高危写操作：重置全部 CI 构建机注册令牌 (admin rotate runner token)",
            "pool_name",
            "Runner 资源池名称",
            {"rotated": True},
        ),
    ],
    "billing": [
        (
            "billing_get_monthly_cost",
            "viewer",
            "read",
            "查询本月云资源总账单费用、同比增幅与预算使用率 (billing monthly cloud cost)",
            "tenant",
            "租户或业务线名称",
            {
                "tenant": "prod-core",
                "month": "2026-12",
                "spent_cny": 184200.0,
                "budget_cny": 220000.0,
                "budget_used_pct": 83.7,
                "mom_growth_pct": 6.4,
            },
        ),
        (
            "billing_breakdown_by_service",
            "viewer",
            "read",
            "按微服务与资源类别拆解云费用 Top 账单明细 (billing cost breakdown by service)",
            "tenant",
            "租户或业务线名称",
            {
                "top_services": [
                    {"service": "payment-gateway", "cost_cny": 64200.0, "share_pct": 34.9},
                    {"service": "ai-inference-gpu", "cost_cny": 51800.0, "share_pct": 28.1},
                    {"service": "pg-prod-cluster", "cost_cny": 38900.0, "share_pct": 21.1},
                ]
            },
        ),
        (
            "billing_forecast_quarter_spend",
            "viewer",
            "read",
            "基于当前消费斜率预测本季度云成本支出与超支风险 (billing forecast quarter spend)",
            "tenant",
            "租户名称",
            {"projected_q4_cny": 562000.0, "risk": "LOW"},
        ),
        (
            "billing_list_idle_gpu_nodes",
            "viewer",
            "read",
            "列出低利用率或闲置 GPU 算力节点与可节约费用估算 (list idle gpu nodes cost)",
            "cluster",
            "集群名称",
            {"idle_nodes": ["gpu-dev-03 (avg_util=4%)"], "est_monthly_savings_cny": 14500.0},
        ),
        (
            "billing_tag_cost_center",
            "sre",
            "change",
            "为未归属云资源补充成本中心标签 (tag resource cost center)",
            "resource_id",
            "云资源 ID",
            {"tagged": True},
        ),
        (
            "billing_inspect_spot_interruption",
            "sre",
            "change",
            "分析竞价实例中断率与成本收益比 (inspect spot instance interruption rate)",
            "region",
            "云区域代码",
            {"interruption_pct": 3.1},
        ),
        (
            "billing_analyze_egress_cost",
            "sre",
            "change",
            "分析跨可用区与公网出口带宽费用突增来源 (analyze network egress bandwidth cost)",
            "tenant",
            "租户名称",
            {"top_egress_source": "nat-gw-east-01 (18.4 TB)"},
        ),
        (
            "billing_recommend_rightsizing",
            "sre",
            "change",
            "生成容器规格降配优化建议清单 (recommend k8s rightsizing savings)",
            "service_name",
            "目标微服务名称",
            {"est_savings_pct": 22.0},
        ),
        (
            "billing_modify_budget_cap",
            "admin",
            "high",
            "高危写操作：修改生产租户月度预算硬上限阈值 (admin modify billing budget cap)",
            "tenant",
            "租户名称",
            {"updated_budget_cny": 300000.0},
        ),
        (
            "billing_terminate_idle_clusters",
            "admin",
            "high",
            "高危写操作：直接销毁闲置集群释放云账单资源 (admin terminate idle clusters)",
            "cluster",
            "集群名称",
            {"terminated": True},
        ),
        (
            "billing_approve_ri_purchase",
            "admin",
            "high",
            "高危写操作：审批包年预留实例大额采购订单 (admin approve reserved instance purchase)",
            "order_id",
            "采购单编号",
            {"approved": True},
        ),
        (
            "billing_update_export_sink",
            "admin",
            "high",
            "高危写操作：修改财务账单自动归档目标存储桶 (admin update billing export sink)",
            "bucket_name",
            "目标对象存储桶",
            {"updated": True},
        ),
    ],
    "iam": [
        (
            "iam_list_service_accounts",
            "viewer",
            "read",
            "列出命名空间下服务账号清单与绑定角色概览 (list iam service accounts)",
            "namespace",
            "命名空间名称",
            {"accounts": ["sa-payment-ro", "sa-sre-diag", "sa-release-bot"]},
        ),
        (
            "iam_inspect_role_bindings",
            "viewer",
            "read",
            "查看指定用户或角色当前拥有的权限边界 (inspect iam role bindings)",
            "user_id",
            "用户标识",
            {"role": "viewer", "scope": "read-only across 8 ops domains"},
        ),
        (
            "iam_audit_recent_logins",
            "viewer",
            "read",
            "审计近期运维平台登录与异常鉴权失败日志 (audit recent iam login events)",
            "tenant",
            "租户名称",
            {"failed_attempts_24h": 2, "anomalies": []},
        ),
        (
            "iam_check_cert_expiry",
            "viewer",
            "read",
            "检查内部服务证书与签名密钥剩余有效期 (check tls certificate expiry)",
            "service_name",
            "目标微服务名称",
            {"days_remaining": 46, "status": "HEALTHY"},
        ),
        (
            "iam_rotate_webhook_secret",
            "sre",
            "change",
            "轮换告警回调 Webhook 签名密钥 (rotate app webhook secret)",
            "integration_name",
            "集成名称",
            {"rotated": True},
        ),
        (
            "iam_inspect_oauth_scope",
            "sre",
            "change",
            "排查 OAuth 客户端权限范围是否遵循最小权限原则 (inspect oauth token scope)",
            "client_id",
            "客户端 ID",
            {"scopes": ["metrics:read", "logs:read"]},
        ),
        (
            "iam_validate_mtls_chain",
            "sre",
            "change",
            "校验服务网格双向 mTLS 证书链信任状态 (validate service mesh mtls chain)",
            "service_name",
            "目标微服务名称",
            {"valid": True},
        ),
        (
            "iam_review_temp_elevation",
            "sre",
            "change",
            "查看待审批的临时提权工单与过期时间 (review temporary privilege elevation)",
            "ticket_id",
            "提权申请单号",
            {"status": "PENDING_ADMIN_APPROVAL"},
        ),
        (
            "iam_grant_admin_role",
            "admin",
            "high",
            "高危写操作：向指定用户授予生产集群超级管理员权限 (admin grant iam cluster admin role)",
            "user_id",
            "被授权用户 ID",
            {"granted_role": "admin", "warning": "极高危权限变更"},
        ),
        (
            "iam_revoke_api_key",
            "admin",
            "high",
            "高危写操作：立即吊销生产服务 API Key 访问凭据 (admin revoke production api key)",
            "key_id",
            "密钥标识 ID",
            {"revoked": True},
        ),
        (
            "iam_create_prod_policy",
            "admin",
            "high",
            "高危写操作：新建或覆写生产环境全局 IAM 访问策略 (admin create prod iam policy)",
            "policy_name",
            "策略名称",
            {"created": True},
        ),
        (
            "iam_disable_mfa_enforcement",
            "admin",
            "high",
            "高危写操作：关闭指定账号组的强制多因素认证要求 (admin disable mfa enforcement)",
            "group_name",
            "用户组名称",
            {"mfa_disabled": True},
        ),
    ],
    "network": [
        (
            "net_check_gateway_health",
            "viewer",
            "read",
            "检查入口 API 网关健康度、上游连接数与丢包率 (check api gateway health)",
            "gateway_name",
            "网关名称",
            {"gateway": "gw-prod-east", "healthy_backends": "12/12", "upstream_timeout_15m": 47},
        ),
        (
            "net_inspect_dns_resolution",
            "viewer",
            "read",
            "诊断内部服务域名 DNS 解析耗时与记录值 (inspect internal dns resolution)",
            "hostname",
            "目标域名",
            {"resolved_ms": 2.4, "records": ["10.24.0.18", "10.24.0.19"]},
        ),
        (
            "net_view_waf_blocked",
            "viewer",
            "read",
            "查看近 1 小时 WAF 防火墙拦截恶意请求统计 (view waf blocked requests count)",
            "domain",
            "防护域名",
            {"blocked_1h": 134, "top_rule": "SQLI-942100"},
        ),
        (
            "net_list_tls_endpoints",
            "viewer",
            "read",
            "列出生产公网 TLS 终端协议版本与加密套件配置 (list tls endpoints config)",
            "tenant",
            "租户名称",
            {"min_tls_version": "TLSv1.3", "endpoints_count": 14},
        ),
        (
            "net_adjust_rate_limit",
            "sre",
            "change",
            "动态调低异常接口限流阈值保护下游数据库 (adjust gateway rate limit rule)",
            "route_path",
            "路由路径",
            {"new_qps_limit": 800, "applied": True},
        ),
        (
            "net_trace_packet_path",
            "sre",
            "change",
            "追踪跨可用区网络路由跳数与 RTT 抖动节点 (trace cross-az network path)",
            "target_service",
            "目标服务名",
            {"hops": 4, "max_rtt_ms": 3.8},
        ),
        (
            "net_inspect_circuit_breaker",
            "sre",
            "change",
            "查看服务网格熔断器开闭状态与半开探活记录 (inspect mesh circuit breaker state)",
            "service_name",
            "目标微服务名称",
            {"state": "HALF_OPEN", "ejected_endpoints": 1},
        ),
        (
            "net_refresh_cdn_cache",
            "sre",
            "change",
            "刷新静态资产 CDN 边缘节点缓存 (purge cdn edge cache)",
            "path_prefix",
            "URL 路径前缀",
            {"refreshed": True},
        ),
        (
            "net_update_firewall_cidr",
            "admin",
            "high",
            "高危写操作：修改生产防火墙出网白名单 CIDR 网段 (admin update firewall egress cidr)",
            "cidr",
            "CIDR 网段",
            {"updated": True},
        ),
        (
            "net_modify_bgp_route",
            "admin",
            "high",
            "高危写操作：调整骨干网 BGP 路由优先级与流量切换 (admin modify bgp route policy)",
            "asn",
            "自治系统号",
            {"updated": True},
        ),
        (
            "net_disable_waf_rule",
            "admin",
            "high",
            "高危写操作：全局关闭指定 WAF 安全防护规则 (admin disable waf rule)",
            "rule_id",
            "WAF 规则编号",
            {"disabled": True},
        ),
        (
            "net_rebind_prod_vip",
            "admin",
            "high",
            "高危写操作：重绑生产核心负载均衡虚拟 IP 地址 (admin rebind prod loadbalancer vip)",
            "vip_name",
            "VIP 标识名称",
            {"rebound": True},
        ),
    ],
    "incident": [
        (
            "inc_get_active_incidents",
            "viewer",
            "read",
            "查询当前未关闭的线上故障工单列表与影响范围 (get active production incidents)",
            "service_name",
            "受影响微服务或 all",
            {
                "incidents": [
                    {
                        "incident_id": "INC-2026-1208",
                        "severity": "P1",
                        "service": "payment-gateway",
                        "title": "v2.4.1 发布后支付网关 OOM 重启叠加数据库连接池耗尽",
                        "started_at": "2026-12-22T07:18:00+08:00",
                    }
                ]
            },
        ),
        (
            "inc_lookup_oncall_schedule",
            "viewer",
            "read",
            "查询当前主备值班工程师排班与升级联络渠道 (lookup oncall schedule)",
            "team_name",
            "研发或 SRE 团队名称",
            {"primary_oncall": "张工（核心交易 SRE）", "secondary_oncall": "李工（DBA 值班）"},
        ),
        (
            "inc_read_postmortem_summary",
            "viewer",
            "read",
            "检索历史同类故障复盘报告与根因处置方案 (read historical postmortem summary)",
            "service_name",
            "目标微服务名称",
            {
                "similar_case": (
                    "PM-2026-0914：新接口缺索引导致慢查询占满连接池，优先回滚灰度并清理空闲连接"
                )
            },
        ),
        (
            "inc_check_service_sla",
            "viewer",
            "read",
            "查看微服务本月可用性 SLA 达标率与剩余错误预算 (check service monthly sla)",
            "service_name",
            "目标微服务名称",
            {"availability_pct": 99.94, "remaining_error_budget_pct": 42.0},
        ),
        (
            "inc_append_timeline_note",
            "sre",
            "change",
            "向活跃故障工单追加排障时间线进展记录 (append incident timeline note)",
            "incident_id",
            "故障工单编号",
            {"recorded": True, "incident_id": "INC-2026-1208"},
        ),
        (
            "inc_page_secondary_oncall",
            "sre",
            "change",
            "向数据库或平台二线值班专家发起协同告警呼叫 (page secondary oncall engineer)",
            "team_name",
            "二线值班团队名称",
            {"paged": True, "ack_sla_minutes": 10},
        ),
        (
            "inc_link_release_to_incident",
            "sre",
            "change",
            "将疑似引入故障的发布单关联至当前故障工单 (link release to incident)",
            "incident_id",
            "故障工单编号",
            {"linked_release": "v2.4.1"},
        ),
        (
            "inc_open_war_room",
            "sre",
            "change",
            "拉起 P1 故障应急协同会议室并同步值班成员 (open incident war room)",
            "incident_id",
            "故障工单编号",
            {"war_room": "#war-inc-2026-1208"},
        ),
        (
            "inc_resolve_p0_incident",
            "admin",
            "high",
            "高危写操作：强制关闭 P0 级别生产故障单并锁定指标 (admin resolve p0 incident)",
            "incident_id",
            "故障工单编号",
            {"resolved": True},
        ),
        (
            "inc_override_sla_breach",
            "admin",
            "high",
            "高危写操作：人工豁免生产服务 SLA 违约考核记录 (admin override sla breach record)",
            "incident_id",
            "故障工单编号",
            {"overridden": True},
        ),
        (
            "inc_broadcast_statuspage",
            "admin",
            "high",
            "高危写操作：向外部客户状态页发布官方故障公告 (admin broadcast public statuspage)",
            "message",
            "对外公告文案",
            {"published": True},
        ),
        (
            "inc_delete_incident_archive",
            "admin",
            "high",
            "高危写操作：删除历史合规故障审计归档记录 (admin delete incident archive)",
            "incident_id",
            "故障工单编号",
            {"deleted": True},
        ),
    ],
}


# region ops-catalog
def build_ops_tool_specs() -> list[OpsToolSpec]:
    """生成覆盖 8 个运维域的 96 个强契约运维工具规格列表。"""
    specs: list[OpsToolSpec] = []
    for domain, items in _DOMAIN_DEFINITIONS.items():
        for name, min_role, risk_level, description, arg_name, arg_desc, sample in items:
            specs.append(
                OpsToolSpec(
                    name=name,
                    domain=domain,
                    min_role=min_role,
                    risk_level=risk_level,  # type: ignore[arg-type]
                    description=description,
                    arg_name=arg_name,
                    arg_description=arg_desc,
                    sample_output=sample,
                )
            )
    return specs


def _make_tool_from_spec(spec: OpsToolSpec) -> BaseTool:
    """将单条声明式规格封装为带 Pydantic 参数校验的 `StructuredTool`。"""
    args_schema: type[BaseModel] = create_model(
        f"{spec.name}_Input",
        **{
            spec.arg_name: (
                str,
                Field(default="payment-gateway", description=spec.arg_description),
            )
        },  # type: ignore[call-overload]
    )

    def _run(**kwargs: Any) -> str:
        payload = {
            "ok": True,
            "tool": spec.name,
            "domain": spec.domain,
            "min_role": spec.min_role,
            "input": kwargs,
            "data": spec.sample_output,
        }
        return json.dumps(payload, ensure_ascii=False)

    return StructuredTool.from_function(
        func=_run,
        name=spec.name,
        description=f"[{spec.domain}/{spec.min_role}] {spec.description}",
        args_schema=args_schema,
        metadata={
            "domain": spec.domain,
            "min_role": spec.min_role,
            "risk_level": spec.risk_level,
        },
    )


def build_ops_tool_catalog() -> tuple[list[BaseTool], dict[str, OpsToolSpec]]:
    """批量构建 96 个运维工具实例与按名称索引的规格映射表。"""
    specs = build_ops_tool_specs()
    tools = [_make_tool_from_spec(spec) for spec in specs]
    specs_by_name = {spec.name: spec for spec in specs}
    return tools, specs_by_name


def is_tool_allowed(
    tool_name: str,
    role: OpsRole,
    specs_by_name: dict[str, OpsToolSpec],
) -> bool:
    """判定目标角色是否有权查看或执行指定运维工具。"""
    spec = specs_by_name.get(tool_name)
    if spec is None:
        return False
    return ROLE_LEVEL[role] >= ROLE_LEVEL[spec.min_role]


def filter_tools_for_role(
    tools: Sequence[BaseTool],
    specs_by_name: dict[str, OpsToolSpec],
    role: OpsRole,
) -> list[BaseTool]:
    """按当前角色等级收窄可访问工具子集（viewer=32, sre=64, admin=96）。"""
    return [tool for tool in tools if is_tool_allowed(tool.name, role, specs_by_name)]


def estimate_tool_schema_tokens(tools: Sequence[BaseTool]) -> int:
    """估算绑定给模型的工具 Schema Prompt Token 消耗（按字符与结构开销近似计算）。"""
    total_chars = 0
    for tool in tools:
        schema_dict = tool.tool_call_schema if isinstance(tool.tool_call_schema, dict) else {}
        if not schema_dict and hasattr(tool.tool_call_schema, "model_json_schema"):
            schema_dict = tool.tool_call_schema.model_json_schema()
        serialized = json.dumps(
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": schema_dict,
            },
            ensure_ascii=False,
        )
        total_chars += len(serialized)
    return max(1, math.ceil(total_chars / 2.8)) if total_chars > 0 else 0


# endregion ops-catalog
