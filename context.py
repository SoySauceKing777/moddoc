from dataclasses import dataclass, field
from typing import List, Dict, Any


# WorkflowContext stores the state passed between agents.
# Each agent enriches this object as the workflow progresses.
@dataclass
class WorkflowContext:

    user_query: str

    # Identified financial product and its underlying asset.
    product: str = None
    underlying: str = None

    # Selected pricing model and the rationale behind it.
    model: str = None
    model_reason: str = None

    # Set by PlannerAgent when ModelAgent found no exact match but an
    # already-wired engine can be legitimately adapted (e.g. an FX option
    # priced via Black-Scholes using the Garman-Kohlhagen reinterpretation).
    # Holds the input relabeling explanation; None when no adaptation was
    # needed or found. InputAgent/DocumentationAgent read this to label
    # fields and explain the equivalence in the product's own terms instead
    # of silently presenting the adapted engine as if purpose-built.
    engine_adaptation_note: str = None

    # Inputs and assumptions needed for the model.
    inputs: list = field(default_factory=list)
    assumptions: list = field(default_factory=list)

    # Retrieved reference context from the document store.
    retrieved_context: str = None

    # Source metadata for traceability in the generated documentation.
    sources: list = field(default_factory=list)

    # Final documentation output and audit trail entries.
    documentation: str = None
    audit_trail: list = field(default_factory=list)

    # User-submitted numeric values for the inputs named by the Input Agent.
    input_values: dict = field(default_factory=dict)

    # Values the Market Data Agent was able to fetch autonomously (spot
    # price, dividend yield, historical volatility, risk-free rate), keyed
    # by symbol, with provenance - {"S": {"value": ..., "source": ..., "ticker": ...}}.
    # These pre-fill input_values above but are always human-overridable.
    autofetched_inputs: dict = field(default_factory=dict)

    # Deterministic QuantLib pricing output (price + Greeks), and whether
    # the identified model is currently supported by the pricing tool.
    pricing_result: dict = None
    pricing_supported: bool = None
    pricing_error: str = None

    # Sensitivity analysis output (price-vs-spot curve, vol-bump Greeks table).
    sensitivity: dict = None

    # Structured, falsifiable validation check results (put-call parity,
    # limiting cases, cross-engine reconciliation, curve-bootstrap
    # consistency, economics-derived invariants, independent-benchmark
    # cross-checks) - computed once by ValidationAgent
    # (agents/validation_agent.py, pricing/validation.py) and consumed by
    # DocumentationAgent's benchmark/scorecard/governance rendering instead
    # of each of those recomputing the challenger models themselves.
    # List[pricing.validation.ValidationCheck].
    validation_results: list = field(default_factory=list)

    # Web-layer run tracking.
    run_id: str = None
    status: str = "pending"
    errors: list = field(default_factory=list)