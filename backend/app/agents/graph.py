"""LangGraph wiring: nodes, conditional edges, checkpointing."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.deps import AgentDeps
from app.agents.nodes.analyst import analyst
from app.agents.nodes.context import load_context
from app.agents.nodes.memory import memory
from app.agents.nodes.planner import planner
from app.agents.nodes.search import search_agent
from app.agents.nodes.validator import validator
from app.agents.nodes.writer import fallback, writer
from app.agents.state import AgentState

NodeFn = Callable[[AgentState], Awaitable[dict[str, Any]]]
NodeWrapper = Callable[[str, NodeFn], NodeFn]

NODES: dict[str, Callable[[AgentState, AgentDeps], Awaitable[dict[str, Any]]]] = {
    "load_context": load_context,
    "planner": planner,
    "search_agent": search_agent,
    "analyst": analyst,
    "writer": writer,
    "validator": validator,
    "fallback": fallback,
    "memory": memory,
}


def route_after_planner(state: AgentState) -> str:
    plan = state["plan"]
    if plan["needs_search"]:
        return "search_agent"
    if plan["needs_analysis"]:
        return "analyst"
    if plan["intent"] == "off_topic":
        return "memory"
    return "writer"


def route_after_search(state: AgentState) -> str:
    status = state["search"]["status"]
    if status in ("clarification", "contradiction", "off_topic"):
        return "memory"
    if state["plan"]["needs_analysis"] and status == "ok":
        return "analyst"
    return "writer"


def make_route_after_validator(max_revisions: int) -> Callable[[AgentState], str]:
    def route(state: AgentState) -> str:
        if state["verdict"]["verdict"] == "approve":
            return "memory"
        if state.get("revisions", 0) < max_revisions:
            return "writer"
        return "fallback"

    return route


def _identity(_: str, fn: NodeFn) -> NodeFn:
    return fn


def build_graph(
    deps: AgentDeps,
    *,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    wrap: NodeWrapper = _identity,
) -> CompiledStateGraph[AgentState, Any, AgentState, AgentState]:
    graph: StateGraph[AgentState, Any, AgentState, AgentState] = StateGraph(AgentState)
    for name, fn in NODES.items():
        bound: NodeFn = partial(fn, deps=deps)  # type: ignore[call-arg]
        graph.add_node(name, wrap(name, bound))  # type: ignore[call-overload]
    graph.add_edge(START, "load_context")
    graph.add_edge("load_context", "planner")
    graph.add_conditional_edges(
        "planner", route_after_planner, ["search_agent", "analyst", "writer", "memory"]
    )
    graph.add_conditional_edges("search_agent", route_after_search, ["analyst", "writer", "memory"])
    graph.add_edge("analyst", "writer")
    graph.add_edge("writer", "validator")
    graph.add_conditional_edges(
        "validator",
        make_route_after_validator(deps.settings.max_revisions),
        ["writer", "memory", "fallback"],
    )
    graph.add_edge("fallback", "memory")
    graph.add_edge("memory", END)
    return graph.compile(checkpointer=checkpointer)
