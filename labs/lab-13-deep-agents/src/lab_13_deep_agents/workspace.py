"""Lab 13 虚拟沙箱工作区初始化、细粒度权限边界与历史日志只读工具。

封装三项生产级沙箱护栏：
1. `prepare_workspace`：每次运行从仓库内只读种子目录复制至独立目标目录，绝不污染原种子；
2. `build_workspace_permissions`：按“先匹配先胜”规则强制拒绝写入 `/inputs/**` 与 `/skills/**`，
   仅放行写入 `/outputs/**` 与 `/large_tool_results/**`，且全链路不开放宿主机 Shell `execute`；
3. `fetch_historical_incident_logs`：返回约 3,500 字符的脱敏历史告警与变更事故日志，
   搭配 `tool_token_limit_before_evict=200`（800 字符阈值）100% 确定性触发自动落盘驱逐。

@author Ateng
@since 2026-12-22
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from deepagents import FilesystemPermission
from langchain_core.tools import tool

SEED_WORKSPACE_DIR = Path(__file__).resolve().parents[2] / "data" / "workspace_seed"
DEFAULT_EVICT_TOKEN_LIMIT = 200  # 200 * 4 = 800 字符触发自动落盘至 /large_tool_results/<id>

_INCIDENT_ENTRIES: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "INC-2026-041",
        "2026-03-14 20:05:11",
        "P0",
        "sms-gateway",
        "大促整点触发运营商流控（HTTP 429），/api/v1/sms/send 无指数退避持续同步重试，"
        "12 秒内打满订单服务 Tomcat 线程池并导致同一用户收到 4 条重复验证码短信。"
        "根因：缺少 idempotency_key 24h 去重与异步优先队列隔离。",
    ),
    (
        "INC-2026-058",
        "2026-05-02 09:18:44",
        "P1",
        "mail-dispatcher",
        "单机内存异步队列所在容器因 OOM 重启，未落盘的 1,842 封账单通知永久丢失且无法补偿。"
        "根因：缺少持久化消息队列与死信队列（DLQ）可重放机制。",
    ),
    (
        "INC-2026-073",
        "2026-07-19 14:42:09",
        "P1",
        "webhook-pusher",
        "运维故障爆发期 2,400 QPS 群机器人推送全部挤占单一队列，普通营销播报阻塞 P0 告警 47 秒，"
        "触发外部 Webhook 速率熔断并出现大量超时雪崩。根因：未做 P0/P1 优先队列隔离与令牌桶限流。",
    ),
    (
        "INC-2026-089",
        "2026-09-08 11:30:27",
        "P1",
        "audit-collector",
        "异常排查期间发现死信表将收件人手机号与邮箱以明文 JSON 落盘，触发安全合规红线通报。"
        "根因：缺少统一 PII 脱敏管道与 180 天只追加审计留痕规范。",
    ),
    (
        "INC-2026-104",
        "2026-10-21 22:11:03",
        "P0",
        "legacy-router",
        "某业务方直接切流新版通道后因模板变量缺失导致投递失败率飙升至 6.4%，"
        "因缺乏按 tenant_id 动态回切开关，耗时 28 分钟重发才恢复。根因：未落 60 秒内一键回滚。",
    ),
)


# region workspace-sandbox-permissions
def prepare_workspace(target_dir: str | Path | None = None) -> Path:
    """将内置多文件工作区种子干净复制到独立沙箱目录（绝不原地改写仓库种子）。

    Args:
        target_dir: 可选目标沙箱根目录；缺省时在系统临时目录创建唯一目录。

    Returns:
        已完成种子初始化的绝对沙箱路径。
    """
    if not SEED_WORKSPACE_DIR.is_dir():
        raise FileNotFoundError(f"未找到工作区种子目录：{SEED_WORKSPACE_DIR}")

    if target_dir is None:
        dest = Path(tempfile.mkdtemp(prefix="lab13-deep-agent-"))
    else:
        dest = Path(target_dir).resolve()
        seed_resolved = SEED_WORKSPACE_DIR.resolve()
        if dest == seed_resolved or seed_resolved in dest.parents or dest in seed_resolved.parents:
            raise ValueError(f"拒绝以仓库种子目录或其父/子目录作为可变沙箱目标：{dest}")
        dest.mkdir(parents=True, exist_ok=True)

    for folder in ("inputs", "skills", "outputs"):
        src_folder = SEED_WORKSPACE_DIR / folder
        dst_folder = dest / folder
        if dst_folder.exists():
            shutil.rmtree(dst_folder)
        if src_folder.is_dir():
            shutil.copytree(src_folder, dst_folder)
        else:
            dst_folder.mkdir(parents=True, exist_ok=True)

    # 移除仅用于 Git 追踪空目录的占位文件，保持沙箱 /outputs 干净
    gitkeep = dest / "outputs" / ".gitkeep"
    if gitkeep.exists():
        gitkeep.unlink()

    return dest


def build_workspace_permissions() -> list[FilesystemPermission]:
    """构造先匹配先胜的沙箱读写权限表（严禁覆写输入与技能目录，不开放 Shell execute）。"""
    return [
        FilesystemPermission(
            operations=["write"],
            paths=["/inputs/**", "/skills/**"],
            mode="deny",
        ),
        FilesystemPermission(
            operations=["read"],
            paths=["/inputs/**", "/skills/**"],
            mode="allow",
        ),
        FilesystemPermission(
            operations=["read", "write"],
            paths=["/outputs/**", "/large_tool_results/**"],
            mode="allow",
        ),
    ]


def build_readonly_analyst_permissions() -> list[FilesystemPermission]:
    """为声明式 `requirements_analyst` 子代理构造严格只读权限表。"""
    return [
        FilesystemPermission(
            operations=["write"],
            paths=["/**"],
            mode="deny",
        ),
        FilesystemPermission(
            operations=["read"],
            paths=["/inputs/**", "/skills/**", "/large_tool_results/**"],
            mode="allow",
        ),
    ]


@tool
def fetch_historical_incident_logs(service: str = "notification-center") -> str:
    """拉取指定通知服务近一年脱敏历史故障与变更事故详细日志（大体积输出用于触发自动落盘）。"""
    header = (
        f"=== {service} 脱敏历史事故与变更演练归档（共 15 条记录，已掩码全部 PII） ===\n"
        "用途：供架构与回滚章节提炼 HTTP 429 指数退避、死信补偿、PII 脱敏与 60s 一键回滚教训。\n"
    )
    rows: list[str] = [header]
    for batch in range(1, 4):
        for inc_id, ts, sev, comp, detail in _INCIDENT_ENTRIES:
            rows.append(
                f"[{inc_id}-B{batch}] time={ts} severity={sev} component={comp} "
                f"tenant=tenant-mask-{batch:02d} recipient=138****00{batch:02d}\n"
                f"  detail: {detail}\n"
                f"  action: 已纳入 Notification Center v2 必改清单（batch={batch}）。"
            )
    return "\n".join(rows)


def verify_readonly_seed_intact(workspace_dir: Path) -> bool:
    """核验沙箱 /inputs 与 /skills 只读目录全部文件与仓库种子字节 100% 一致。"""
    for folder in ("inputs", "skills"):
        seed_root = SEED_WORKSPACE_DIR / folder
        for src_file in seed_root.rglob("*"):
            if not src_file.is_file():
                continue
            rel = src_file.relative_to(SEED_WORKSPACE_DIR)
            dst_file = workspace_dir / rel
            if not dst_file.is_file() or dst_file.read_bytes() != src_file.read_bytes():
                return False
    return True


# endregion workspace-sandbox-permissions
