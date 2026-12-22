"""Lab 06 隔离崩溃演示 Worker（供 crash-resume 场景模拟真实 OOM/SIGKILL 硬退出）。

该内部入口仅读取父进程环境与显式本地路径参数，复用公共 `open_checkpointer` 与
`build_inspection_graph`，在完成耗时 `extract_snapshot` 节点后于 `validate_rules`
触发 `os._exit(137)`，确保 `durability="sync"` 与 `durability="exit"` 差异 100% 真实无造假。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Literal

from lab_06_checkpoints_time_travel.graph import (
    build_inspection_graph,
    create_initial_inspection_state,
)
from lab_06_checkpoints_time_travel.schemas import DurabilityMode, InspectionState
from langchain_learning import Settings, open_checkpointer


def main(argv: list[str] | None = None) -> None:
    """运行单次巡检并在 validate_rules 触发硬退出模拟容器 OOM Kill（exit code 137）。"""
    parser = argparse.ArgumentParser(description="Lab 06 Durability 硬崩溃模拟 Worker")
    parser.add_argument("--thread-id", required=True)
    parser.add_argument("--durability", choices=("sync", "exit"), required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--threshold", type=float, required=True)
    parser.add_argument("--local-dir", required=True)
    parser.add_argument("--backend-mode", choices=("auto", "local"), required=True)
    parser.add_argument("--counter-file", required=True)
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args(argv)

    backend_mode: Literal["auto", "local"] = args.backend_mode
    durability: DurabilityMode = args.durability
    # local 模式显式禁用 .env 加载，防止宿主机 .env 含 POSTGRES_URI 时与离线单测主进程串库
    env_file = None if backend_mode == "local" else ".env"
    cfg = Settings(
        _env_file=env_file,
        STORAGE_BACKEND_MODE=backend_mode,
        STORAGE_LOCAL_DIR=Path(args.local_dir),
    )
    counter_path = Path(args.counter_file)
    extract_counter = {"count": 0}

    def _hard_kill_on_validate(_state: InspectionState) -> None:
        # 崩溃前落盘本次拉数次数，随后以 SIGKILL 等价码 137 立刻退出（跳过 Python __exit__）
        counter_path.write_text(str(extract_counter["count"]), encoding="utf-8")
        os._exit(137)

    with open_checkpointer(settings=cfg, db_path=args.db_path) as cp:
        graph = build_inspection_graph(
            checkpointer=cp,
            settings=cfg,
            on_validate_hook=_hard_kill_on_validate,
            extract_counter=extract_counter,
        )
        initial_state = create_initial_inspection_state(
            job_id=args.job_id,
            threshold=args.threshold,
            branch_label=f"worker-{durability}",
        )
        graph.invoke(
            initial_state,
            config={"configurable": {"thread_id": args.thread_id}},
            durability=durability,
        )


if __name__ == "__main__":
    main()
