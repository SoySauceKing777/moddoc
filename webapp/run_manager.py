# webapp/run_manager.py

import dataclasses
import queue
import threading
import uuid

from context import WorkflowContext
from framework import ModDocFramework
from agents.audit_agent import build_audit_record


# Which context fields each pipeline stage populates - used to trim the
# SSE payload for that stage down to just what's new, rather than
# resending the whole (growing) context on every event.
STAGE_FIELDS = {
    "product": ["product", "underlying"],
    "retrieval": ["retrieved_context", "sources"],
    "model": ["model", "model_reason"],
    "planner": ["model", "model_reason", "engine_adaptation_note"],
    "input": ["inputs"],
    "market_data": ["input_values", "autofetched_inputs"],
    "assumptions": ["assumptions"],
    "pricing": ["pricing_result", "pricing_supported", "pricing_error"],
    "sensitivity": ["sensitivity"],
    "validation": ["validation_results"],
    "documentation": ["documentation"],
}


class RunManager:
    """Drives the ModDoc pipeline in background threads, one agent stage at
    a time, and exposes each run's progress as a stream of events - so a
    web frontend can watch each agent stage complete live, without
    blocking on the whole (slow, LLM-backed) pipeline.
    """

    def __init__(self):
        self._framework = ModDocFramework()
        self._runs = {}
        self._lock = threading.Lock()

    def start_run(self, query: str) -> str:
        run_id = str(uuid.uuid4())

        with self._lock:
            self._runs[run_id] = {
                "context": None,
                "events": queue.Queue(),
            }

        thread = threading.Thread(target=self._run_until_input, args=(run_id, query), daemon=True)
        thread.start()

        return run_id

    def submit_inputs(self, run_id: str, input_values: dict):
        thread = threading.Thread(target=self._resume, args=(run_id, input_values), daemon=True)
        thread.start()

    def context_dict(self, run_id: str):
        run = self._runs.get(run_id)

        if not run or run["context"] is None:
            return None

        return dataclasses.asdict(run["context"])

    def events(self, run_id: str):
        """Generator yielding {"event":..., "data":...} dicts for a run, in order.

        Stops after a terminal event (awaiting_input / unsupported /
        run_complete / run_error) so each SSE connection corresponds to one
        phase of the run.
        """

        run = self._runs.get(run_id)

        if not run:
            yield {"event": "run_error", "data": {"error": f"Unknown run_id {run_id}"}}
            return

        q = run["events"]

        while True:
            item = q.get()
            yield item

            if item["event"] in ("awaiting_input", "unsupported", "run_complete", "run_error"):
                return

    def _run_stages(self, run_id, context, stages_with_agents):
        run = self._runs[run_id]
        q = run["events"]

        for stage, agent in stages_with_agents:
            q.put({"event": "stage_start", "data": {"stage": stage}})

            try:
                context = agent.run(context)
            except Exception as error:
                context.errors.append({"stage": stage, "error": str(error)})
                context.status = "error"
                run["context"] = context

                q.put({"event": "run_error", "data": {"stage": stage, "error": str(error)}})

                return None

            run["context"] = context

            q.put({"event": "stage_complete", "data": {"stage": stage, **self._trim(context, STAGE_FIELDS[stage])}})

        return context

    def _run_until_input(self, run_id, query):
        context = WorkflowContext(user_query=query, run_id=run_id, status="running")
        self._runs[run_id]["context"] = context

        context = self._run_stages(
            run_id,
            context,
            [
                ("product", self._framework.product_agent),
                ("retrieval", self._framework.retrieval_agent),
                ("model", self._framework.model_agent),
            ],
        )

        if context is None:
            return

        if context.model == "UNKNOWN":
            context = self._run_stages(run_id, context, [("planner", self._framework.planner_agent)])

            if context is None:
                return

        if context.model == "UNKNOWN":
            context.status = "unsupported"
            self._runs[run_id]["context"] = context

            self._runs[run_id]["events"].put(
                {
                    "event": "unsupported",
                    "data": self._trim(context, ["product", "underlying", "model", "model_reason"]),
                }
            )

            return

        context = self._run_stages(
            run_id,
            context,
            [
                ("input", self._framework.input_agent),
                ("market_data", self._framework.market_data_agent),
            ],
        )

        if context is None:
            return

        context.status = "awaiting_input"
        self._runs[run_id]["context"] = context

        self._runs[run_id]["events"].put(
            {
                "event": "awaiting_input",
                "data": self._trim(
                    context, ["inputs", "product", "model", "input_values", "autofetched_inputs"]
                ),
            }
        )

    def _resume(self, run_id, input_values):
        run = self._runs[run_id]
        context = run["context"]

        context.input_values = input_values
        context.status = "running"

        stages = [
            ("assumptions", self._framework.assumption_agent),
            ("pricing", self._framework.pricing_agent),
            ("sensitivity", self._framework.sensitivity_agent),
            ("validation", self._framework.validation_agent),
            ("documentation", self._framework.documentation_agent),
        ]

        context = self._run_stages(run_id, context, stages)

        if context is None:
            return

        context.status = "completed"
        self._framework.audit_agent.log(build_audit_record(context))

        run["context"] = context

        run["events"].put({"event": "run_complete", "data": dataclasses.asdict(context)})

    @staticmethod
    def _trim(context, fields):
        full = dataclasses.asdict(context)
        return {field: full[field] for field in fields if field in full}


run_manager = RunManager()
