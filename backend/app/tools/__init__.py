"""Agent tools. `default_registry()` wires every tool used by the graph."""

from __future__ import annotations

from app.tools.base import ToolRegistry
from app.tools.catalog import (
    CompareApartmentsTool,
    ListComplexesTool,
    MarketStatsTool,
    MortgageTool,
    ReplyWithoutSearchTool,
    SearchApartmentsTool,
)
from app.tools.python_sandbox import RunPythonTool

SEARCH_AGENT_TOOLS = ["search_apartments", "reply_without_search"]
ANALYST_TOOLS = [
    "market_stats",
    "mortgage_calc",
    "compare_apartments",
    "list_complexes",
    "run_python",
]


def default_registry() -> ToolRegistry:
    return ToolRegistry(
        [
            SearchApartmentsTool(),
            ReplyWithoutSearchTool(),
            ListComplexesTool(),
            MarketStatsTool(),
            CompareApartmentsTool(),
            MortgageTool(),
            RunPythonTool(),
        ]
    )
