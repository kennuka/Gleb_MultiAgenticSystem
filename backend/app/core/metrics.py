"""Prometheus metrics shared by api, worker and sync processes."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

_LATENCY_BUCKETS = (0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60, 120, 300, 600)

# ---------------------------------------------------------------- product / agent
RUNS_TOTAL = Counter("agent_runs_total", "Finished runs by terminal status", ["status"])
RUNS_SUBMITTED = Counter("agent_runs_submitted_total", "Runs accepted by the API")
RUN_DURATION = Histogram(
    "agent_run_duration_seconds",
    "Wall time from claim to terminal status",
    ["status"],
    buckets=_LATENCY_BUCKETS,
)
RUN_QUEUE_WAIT = Histogram(
    "agent_run_queue_wait_seconds", "Time a run waited in the queue", buckets=_LATENCY_BUCKETS
)
RUN_STEPS = Histogram(
    "agent_run_steps", "NodeRuns per run (trajectory length)", buckets=(1, 2, 3, 4, 5, 6, 8, 10, 15)
)
NODE_DURATION = Histogram(
    "agent_node_duration_seconds",
    "NodeRun duration by node and status",
    ["node", "status"],
    buckets=_LATENCY_BUCKETS,
)
NODE_RUNS = Counter("agent_node_runs_total", "NodeRuns by node and status", ["node", "status"])
VALIDATOR_VERDICTS = Counter(
    "validator_verdicts_total", "Validator decisions", ["verdict", "source"]
)
GROUNDING_VIOLATIONS = Counter(
    "grounding_violations_total", "Unsupported numbers / references in drafts", ["kind"]
)
REVISIONS = Histogram("agent_revisions", "Writer revisions per run", buckets=(0, 1, 2, 3))
FALLBACK_ANSWERS = Counter("agent_fallback_answers_total", "Runs answered by the template")
INTENTS = Counter("agent_intents_total", "Planner intents", ["intent", "complexity"])
TOOL_CALLS = Counter("tool_calls_total", "Tool invocations", ["tool", "status"])
TOOL_DURATION = Histogram(
    "tool_duration_seconds", "Tool latency", ["tool"], buckets=_LATENCY_BUCKETS
)
TOOL_CACHE = Counter("tool_cache_total", "Tool cache lookups", ["tool", "result"])
FEEDBACK = Counter("run_feedback_total", "User feedback on answers", ["score"])
MEMORY_FACTS_WRITTEN = Counter(
    "memory_facts_written_total", "Long-term facts written", ["operation"]
)
MEMORY_RETRIEVALS = Counter("memory_retrievals_total", "Long-term memory lookups", ["kind"])

# ---------------------------------------------------------------------------- LLM
LLM_REQUESTS = Counter(
    "llm_requests_total", "LLM requests", ["role", "model", "provider", "status"]
)
LLM_TOKENS = Counter("llm_tokens_total", "LLM tokens", ["role", "model", "kind"])
LLM_LATENCY = Histogram(
    "llm_request_duration_seconds",
    "LLM request latency",
    ["role", "model"],
    buckets=_LATENCY_BUCKETS,
)
LLM_COST = Counter("llm_cost_usd_total", "Estimated LLM cost in USD", ["role", "model"])
LLM_ESCALATIONS = Counter(
    "llm_escalations_total", "Requests escalated to a stronger model", ["from_role", "to_role"]
)
LLM_INVALID_OUTPUT = Counter(
    "llm_invalid_output_total", "Unparseable / schema-invalid model outputs", ["role", "kind"]
)

# ---------------------------------------------------------------------- infrastructure
QUEUE_DEPTH = Gauge("runs_queue_depth", "Runs waiting in the queue")
RUNS_IN_PROGRESS = Gauge("runs_in_progress", "Runs being executed by this worker")
LEASES_LOST = Counter("worker_leases_lost_total", "Runs whose lease was lost mid-execution")
RUNS_REQUEUED = Counter("worker_runs_requeued_total", "Expired leases returned to the queue")
SANDBOX_EXECUTIONS = Counter(
    "sandbox_executions_total", "Code executions requested from the sandbox", ["status"]
)
SYNC_RUNS = Counter("catalog_sync_runs_total", "Catalog synchronisations", ["status"])
SYNC_LAST_SUCCESS = Gauge(
    "catalog_sync_last_success_timestamp_seconds", "Unix time of the last successful sync"
)
CATALOG_AVAILABLE = Gauge("catalog_available_apartments", "Available apartments in the catalog")
EVAL_SCORE = Gauge("eval_score", "Latest offline evaluation metrics", ["metric", "model"])
