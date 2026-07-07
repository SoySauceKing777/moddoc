from dataclasses import dataclass, field
from typing import List, Dict, Any



@dataclass
class WorkflowContext:

    user_query: str

    product: str = None
    underlying: str = None

    model: str = None
    model_reason: str = None

    inputs: list = field(default_factory=list)

    assumptions: list = field(default_factory=list)

    retrieved_context: str = None

    sources: list = field(default_factory=list)

    documentation: str = None

    audit_trail: list = field(default_factory=list)