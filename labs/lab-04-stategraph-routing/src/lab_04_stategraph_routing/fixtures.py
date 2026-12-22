"""Lab 04 内置 3 组确定性仿真 PR Diff 样本（严禁混入真实凭据或私钥字面量）。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from lab_04_stategraph_routing.schemas import PRScenarioSample, ScenarioName

# region pr-fixtures
PR_SCENARIOS: dict[ScenarioName, PRScenarioSample] = {
    "clean": PRScenarioSample(
        scenario="clean",
        pr_id="PR-412",
        pr_title="refactor(orders): 使用参数化查询并显式设置下游超时",
        author="lin.chen",
        target_file="services/order_repo.py",
        diff="""\
--- a/services/order_repo.py
+++ b/services/order_repo.py
@@ -8,6 +8,7 @@ def get_order_detail(cursor, order_id: str, notify_url: str):
     sql = "SELECT id, status, amount_cents FROM orders WHERE id = %s"
     cursor.execute(sql, (order_id,))
+    resp = requests.get(notify_url, timeout=5)
-    resp = requests.get(notify_url, timeout=10)
     return cursor.fetchone(), resp.status_code
""",
    ),
    "autofix": PRScenarioSample(
        scenario="autofix",
        pr_id="PR-418",
        pr_title="feat(orders): 新增按状态筛选订单并触发 Webhook 通知",
        author="wei.zhou",
        target_file="services/order_repo.py",
        diff="""\
--- a/services/order_repo.py
+++ b/services/order_repo.py
@@ -12,6 +12,7 @@ def fetch_orders_by_status(cursor, status: str, webhook_url: str):
+    sql = f"SELECT id, status FROM orders WHERE status = '{status}'"
+    cursor.execute(sql)
+    resp = requests.get(webhook_url)
     return cursor.fetchall(), resp.status_code
""",
    ),
    "circuit-break": PRScenarioSample(
        scenario="circuit-break",
        pr_id="PR-429",
        pr_title="feat(export): 接入旧版财务明细裸 SQL 导出客户端",
        author="ming.wu",
        target_file="services/finance_export.py",
        diff="""\
--- a/services/finance_export.py
+++ b/services/finance_export.py
@@ -1,6 +1,7 @@
 # ALLOWED-EXPORT-API: legacy_export_client
 # CONSTRAINT: 禁止引入未安装的第三方包，必须保留 export_ledger 导出入口
 def export_ledger(tenant_id: str, sql_expr: str):
+    return legacy_export_client.query_raw(sql_expr)
""",
    ),
}


def get_pr_scenario(scenario: ScenarioName) -> PRScenarioSample:
    """按名称获取内置 PR 变更样本。"""
    if scenario not in PR_SCENARIOS:
        valid = ", ".join(PR_SCENARIOS)
        raise ValueError(f"未知 PR 审查场景：{scenario!r}，可选值为：{valid}。")
    return PR_SCENARIOS[scenario]


# endregion pr-fixtures
