"""
context_metrics.py - observability for the retrieval layer.

Deliberately separate from context_budget.py. A budget is an input constraint
enforced during retrieval; a metric is an observation recorded after it. Mixing
them yields a record whose fields are half-meaningless at construction time -
`input_tokens`, for instance, cannot be known by a retrieval tool at all, only
by the agent run that contained it.

TWO RECORD KINDS, ONE run_id
  kind="retrieval"  one per tool call (retrieve_context / expand_node /
                    get_evidence). Written by the tool handler, with the
                    run-level token fields left None.
  kind="run"        one per agent run. Written by retrieval_agent after the
                    ResultMessage arrives, carrying the only EXACT token counts
                    available anywhere in this system.

  They are correlated by run_id, so the viewer can show "this run made 2
  retrieval calls costing 1,842 estimated context tokens, and actually consumed
  12,431 input tokens". Joining them is the only way to compare our local
  estimate against ground truth - see reconcile().

Mirrors quant_model_graph.append_research_log/read_research_log
(quant_model_graph.py:606/620) exactly: append-only JSON Lines, never rewritten
in place, so the file is a complete audit trail across runs.
"""

from __future__ import annotations

import json
import os
import statistics
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

ROOT = Path(__file__).parent
CONTEXT_METRICS_PATH = ROOT / "context_metrics.jsonl"

# Set by retrieval_agent for the duration of one agent run so tool calls can
# stamp themselves with it. A plain module global is enough here: the agent runs
# one question per process, and the alternative (threading a run id through the
# MCP tool signature) would put plumbing into the tool schema the model sees.
_CURRENT_RUN_ID: Optional[str] = None


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def set_run_id(run_id: Optional[str]) -> None:
    global _CURRENT_RUN_ID
    _CURRENT_RUN_ID = run_id


def current_run_id() -> str:
    return _CURRENT_RUN_ID or "adhoc"


@dataclass
class ContextMetrics:
    """One retrieval observation. Every field is something measured, not
    configured - the configured limits live on ContextBudget."""

    # identity
    tool: str
    query: str
    run_id: str = field(default_factory=current_run_id)
    call_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    query_class: str = ""
    profile: str = ""
    index_version: str = ""
    visibility: str = "approved_only"

    # retrieval shape
    candidate_count: int = 0           # before gating
    candidates_after_gate: int = 0
    seeds_expanded: int = 0
    traversed_nodes: int = 0
    hops_used: int = 0
    facts_considered: int = 0
    facts_selected: int = 0
    drafts_referenced: int = 0         # pointer-only mentions; never content

    # budget outcome
    retrieval_tokens: int = 0          # estimate_tokens(packet text)
    retrieval_chars: int = 0
    max_tokens: int = 0
    utilization: float = 0.0
    truncation_reason: Optional[str] = None

    # timing
    elapsed_ms: float = 0.0
    embed_ms: float = 0.0

    def to_record(self) -> dict[str, Any]:
        return {"kind": "retrieval", **asdict(self)}


def _append(record: dict[str, Any]) -> None:
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), **record}
    with open(CONTEXT_METRICS_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, default=str) + "\n")


def append_metrics(metrics: ContextMetrics) -> None:
    _append(metrics.to_record())


def append_run(run_id: str, *, input_tokens: Optional[int] = None,
               output_tokens: Optional[int] = None,
               cache_read_tokens: Optional[int] = None,
               tool_calls: Optional[int] = None,
               num_turns: Optional[int] = None,
               total_cost_usd: Optional[float] = None,
               question: str = "") -> None:
    """The run-level record. These are the only EXACT token counts in the
    system - everything else in this module is a local estimate."""
    _append({
        "kind": "run", "run_id": run_id, "question": question,
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens, "tool_calls": tool_calls,
        "num_turns": num_turns, "total_cost_usd": total_cost_usd,
    })


def read_metrics(limit: int = 200) -> list[dict[str, Any]]:
    if not CONTEXT_METRICS_PATH.exists():
        return []
    with open(CONTEXT_METRICS_PATH, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    return rows[-limit:]


def reconcile(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Joins retrieval records to their run record by run_id, so estimated
    retrieval tokens can be compared against the run's actual input tokens."""
    runs = {r["run_id"]: r for r in records if r.get("kind") == "run"}
    out = []
    for r in records:
        if r.get("kind") != "retrieval":
            continue
        run = runs.get(r.get("run_id"), {})
        out.append({**r,
                    "run_input_tokens": run.get("input_tokens"),
                    "run_output_tokens": run.get("output_tokens"),
                    "run_tool_calls": run.get("tool_calls"),
                    "run_total_cost_usd": run.get("total_cost_usd")})
    return out


def summarize(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate view for the developer viewer's context panel."""
    retrievals = [r for r in records if r.get("kind") == "retrieval"]
    if not retrievals:
        return {"retrievals": 0}
    toks = [r.get("retrieval_tokens", 0) for r in retrievals]
    utils = [r.get("utilization", 0.0) for r in retrievals]
    lat = sorted(r.get("elapsed_ms", 0.0) for r in retrievals)

    def p95(xs: list[float]) -> float:
        return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))] if xs else 0.0

    return {
        "retrievals": len(retrievals),
        "runs": len({r.get("run_id") for r in retrievals}),
        "mean_utilization": round(statistics.fmean(utils), 4) if utils else 0.0,
        "tokens_p95": p95(sorted(toks)),
        "tokens_max": max(toks) if toks else 0,
        "latency_ms_p95": round(p95(lat), 1),
        "truncated": sum(1 for r in retrievals if r.get("truncation_reason")),
        "draft_pointers": sum(r.get("drafts_referenced", 0) for r in retrievals),
        "hard_budget_breaches": sum(
            1 for r in retrievals
            if r.get("max_tokens") and r.get("retrieval_tokens", 0) > r["max_tokens"]
        ),
    }


def format_usage_line(m: ContextMetrics) -> str:
    """The compact line printed after every retrieval-agent run."""
    trunc = m.truncation_reason or "none"
    return (
        f"[context] {m.tool} q={m.query_class} prof={m.profile} "
        f"cand={m.candidates_after_gate}/{m.candidate_count} seeds={m.seeds_expanded} "
        f"hops={m.hops_used} facts={m.facts_selected}/{m.facts_considered} "
        f"ctx={m.retrieval_tokens:,}/{m.max_tokens:,} tok ({m.utilization:.0%}) "
        f"drafts={m.drafts_referenced} trunc={trunc} {m.elapsed_ms:.0f}ms"
    )


def format_run_line(*, input_tokens=None, output_tokens=None, cache_read_tokens=None,
                    tool_calls=None, num_turns=None, total_cost_usd=None) -> str:
    def n(v):
        return f"{v:,}" if isinstance(v, int) else "-"
    cost = f"${total_cost_usd:.4f}" if isinstance(total_cost_usd, (int, float)) else "-"
    return (f"[run tokens] in={n(input_tokens)} out={n(output_tokens)} "
            f"cache_read={n(cache_read_tokens)} tools={tool_calls if tool_calls is not None else '-'} "
            f"turns={num_turns if num_turns is not None else '-'} cost={cost}")
