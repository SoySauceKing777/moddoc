# agents/audit_agent.py

import dataclasses
import json
import threading
from datetime import datetime


_write_lock = threading.Lock()


# Persists a structured audit record for each workflow run.
class AuditAgent:

    def log(self, record):

        # Add a timestamp so each run can be traced and reviewed later.
        record["timestamp"] = str(datetime.now())

        # The web layer can run concurrent requests against this same
        # append-mode file, so guard the write to avoid interleaving two
        # writes into one corrupted line.
        with _write_lock:
            with open(
                "audit_logs/audit_log.json",
                "a"
            ) as f:

                f.write(json.dumps(record))
                f.write("\n")


def build_audit_record(context):
    """Build the full audit record for a completed run.

    Includes retrieved_context/sources/documentation/pricing/sensitivity,
    which the original record omitted despite the project's stated
    auditability goal.
    """

    return {
        "run_id": context.run_id,
        "query": context.user_query,
        "product": context.product,
        "underlying": context.underlying,
        "model": context.model,
        "model_reason": context.model_reason,
        "inputs": context.inputs,
        "input_values": context.input_values,
        "assumptions": context.assumptions,
        "retrieved_context": context.retrieved_context,
        "sources": context.sources,
        "pricing_result": context.pricing_result,
        "pricing_supported": context.pricing_supported,
        "pricing_error": context.pricing_error,
        "sensitivity": context.sensitivity,
        # ValidationCheck dataclass instances -> plain dicts, so json.dumps
        # in AuditAgent.log doesn't choke on them.
        "validation_results": [dataclasses.asdict(check) for check in (context.validation_results or [])],
        "documentation": context.documentation,
        "status": context.status,
        "errors": context.errors,
        "audit_trail": context.audit_trail,
    }
