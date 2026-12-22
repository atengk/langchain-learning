"""生产变更幂等执行账本（Idempotent Execution Ledger）。

将带副作用的变更执行收束在独立下游节点中，通过 `idempotency_key` 严格保证即便
LangGraph 恢复或外层重投递触发重复调用，同一变更计划的真实副作用也只执行一次。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

from threading import Lock

from lab_11_human_in_the_loop.schemas import ChangePlan, ExecutionReceipt


# region idempotent-ledger
class ChangeExecutionLedger:
    """基于 `idempotency_key` 的生产变更幂等去重账本。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._receipts: dict[str, ExecutionReceipt] = {}
        self._execution_counts: dict[str, int] = {}

    def execute_once(self, plan: ChangePlan) -> ExecutionReceipt:
        """按 `plan.idempotency_key` 幂等执行生产变更，重复提交返回去重回执。"""
        with self._lock:
            existing = self._receipts.get(plan.idempotency_key)
            if existing is not None:
                return existing.model_copy(
                    update={
                        "deduplicated": True,
                        "note": (
                            f"命中幂等键 {plan.idempotency_key}，跳过重复变更执行"
                            f"（真实执行次数维持 {existing.execution_count}）。"
                        ),
                    }
                )

            self._execution_counts[plan.idempotency_key] = 1
            receipt = ExecutionReceipt(
                change_id=plan.change_id,
                idempotency_key=plan.idempotency_key,
                service=plan.service,
                environment=plan.environment,
                applied_replicas=plan.target_replicas,
                applied_canary_percent=plan.canary_percent,
                execution_count=1,
                deduplicated=False,
                note=(
                    f"已执行 {plan.service} ({plan.environment}) 变更："
                    f"{plan.target_replicas} 副本 / {plan.canary_percent}% 灰度。"
                ),
            )
            self._receipts[plan.idempotency_key] = receipt
            return receipt

    def execution_count_for(self, idempotency_key: str) -> int:
        """查询指定幂等键对应的真实副作用执行次数。"""
        with self._lock:
            return self._execution_counts.get(idempotency_key, 0)

    @property
    def total_executions(self) -> int:
        """返回账本累计触发的真实副作用总次数。"""
        with self._lock:
            return sum(self._execution_counts.values())


# endregion idempotent-ledger
