"""IronTools unified distribution, CLI, MCP server, pipelines, and local Web UI."""
from __future__ import annotations

__version__ = "0.1.0"

from .config import (
    CONFIG_FILENAME,
    DEFAULT_CONFIG,
    WORKSPACE_DIRNAME,
    ConfigError,
    discover_config,
    init_workspace,
    load_config,
    loads_toml,
    parse_toml_fallback,
    render_starter_config,
)
from .formats import (
    CaseResult,
    Finding,
    render_sarif,
    to_github_summary,
    to_junit_xml,
    to_sarif,
)
from .registry import (
    STAGES,
    TOOLS,
    ToolSpec,
    ToolUnavailableError,
    check_tool_health,
    ensure_tool_paths,
    find_repo_root,
    get_tool,
    import_tool,
    list_tools,
    normalize_tool_name,
)

__all__ = [
    "__version__",
    "CONFIG_FILENAME",
    "DEFAULT_CONFIG",
    "WORKSPACE_DIRNAME",
    "ConfigError",
    "discover_config",
    "init_workspace",
    "load_config",
    "loads_toml",
    "parse_toml_fallback",
    "render_starter_config",
    "CaseResult",
    "Finding",
    "render_sarif",
    "to_github_summary",
    "to_junit_xml",
    "to_sarif",
    "STAGES",
    "TOOLS",
    "ToolSpec",
    "ToolUnavailableError",
    "check_tool_health",
    "ensure_tool_paths",
    "find_repo_root",
    "get_tool",
    "import_tool",
    "list_tools",
    "normalize_tool_name",
]
