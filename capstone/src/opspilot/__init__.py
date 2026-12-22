"""OpsPilot 企业级研发故障应急与变更审批多智能体综合实战包。

集中暴露领域 Schema、Milvus 混合精排运维语料、共享 WAL SQLite 运行态、
双传输 FastMCP 服务工厂以及统一异步运行时自举入口。

@author Ateng
@since 2026-12-22
"""

from opspilot.changeops_mcp import CHANGEOPS_STDIO_SCRIPT, build_changeops_mcp_server
from opspilot.knowledge import (
    DEFAULT_COLLECTION_NAME,
    DEFAULT_KNOWLEDGE_DIR,
    KnowledgeSearchResult,
    aindex_ops_knowledge_base,
    asearch_ops_knowledge_base,
    build_ops_filter_expr,
    index_ops_knowledge_base,
    load_and_split_ops_docs,
    search_ops_knowledge_base,
)
from opspilot.ops_store import DEFAULT_OPS_DB_PATH, SharedOpsStateStore, init_shared_ops_db
from opspilot.runtime import (
    OpsPilotRuntime,
    build_opspilot_mcp_config,
    extract_mcp_json_payload,
    open_opspilot_runtime,
    run_foundation_probe,
    verify_bare_stdio_path_rejected,
)
from opspilot.schemas import (
    ALLOWED_CHANGE_ACTIONS,
    ALLOWED_EDITABLE_PARAM_KEYS,
    ALLOWED_SERVICES,
    ApprovalDecision,
    ExecutionReceipt,
    HealthVerification,
    IncidentAlert,
    OpsPilotState,
    PostmortemReport,
    RemediationPlan,
    RunbookCitation,
    RunbookEvidence,
    RuntimeProbeReport,
    TelemetryFinding,
    TriageBrief,
)
from opspilot.telemetry_mcp import build_telemetry_mcp_server, run_telemetry_http_server

__version__ = "0.1.0"

__all__ = [
    "ALLOWED_CHANGE_ACTIONS",
    "ALLOWED_EDITABLE_PARAM_KEYS",
    "ALLOWED_SERVICES",
    "ApprovalDecision",
    "CHANGEOPS_STDIO_SCRIPT",
    "DEFAULT_COLLECTION_NAME",
    "DEFAULT_KNOWLEDGE_DIR",
    "DEFAULT_OPS_DB_PATH",
    "ExecutionReceipt",
    "HealthVerification",
    "IncidentAlert",
    "KnowledgeSearchResult",
    "OpsPilotRuntime",
    "OpsPilotState",
    "PostmortemReport",
    "RemediationPlan",
    "RunbookCitation",
    "RunbookEvidence",
    "RuntimeProbeReport",
    "SharedOpsStateStore",
    "TelemetryFinding",
    "TriageBrief",
    "__version__",
    "aindex_ops_knowledge_base",
    "asearch_ops_knowledge_base",
    "build_changeops_mcp_server",
    "build_ops_filter_expr",
    "build_opspilot_mcp_config",
    "build_telemetry_mcp_server",
    "extract_mcp_json_payload",
    "index_ops_knowledge_base",
    "init_shared_ops_db",
    "load_and_split_ops_docs",
    "open_opspilot_runtime",
    "run_foundation_probe",
    "run_telemetry_http_server",
    "search_ops_knowledge_base",
    "verify_bare_stdio_path_rejected",
]
