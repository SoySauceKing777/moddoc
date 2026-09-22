"""Local end-to-end submission service with persistent, cancellable jobs."""
from __future__ import annotations
import base64
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
import model_cards as cards
import model_schema as ms
from pricing_engine import ADAPTERS, compare, price, requirements
from workbook_execution import inspect_workbook, validate_binding, execute_workbook
from workbench_store import Store, digest, now

ROOT = Path(__file__).parent
ARTIFACTS = ROOT / "output" / "workbench"


class Workflow:
    def __init__(self, database=None, artifacts=None):
        self.store = Store(database)
        self.artifacts = Path(artifacts or ARTIFACTS)
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.processes = {}
        self.lock = threading.RLock()

    def upload(self, name, content):
        if Path(name).suffix.lower() != ".xlsx": raise ValueError("Only .xlsx submissions are supported")
        payload = base64.b64decode(content, validate=True)
        if len(payload)>50*1024*1024: raise ValueError("Upload exceeds 50 MB")
        identifier = uuid.uuid4().hex
        path = self.artifacts / (identifier + ".xlsx")
        path.write_bytes(payload)
        inspection = inspect_workbook(path)
        record = {**inspection, "original_name": Path(name).name, "path": str(path.resolve()), "created_at": now()}
        if inspection["state"] == "identified":
            card = cards.ensure_adapter_card(inspection["adapter_candidates"][0])
            record["card_snapshot_id"] = self.store.snapshot(card)["id"]
        return self.store.put("submission", record, identifier)

    def bind(self, identifier, payload):
        submission = self.store.get("submission", identifier)
        binding = {**payload, "workbook_sha256": submission["workbook_sha256"]}
        adapter = binding.get("adapter")
        if adapter not in ADAPTERS: raise ValueError("Unsupported adapter")
        if not binding.get("reviewed_by") and submission["state"] != "identified": raise ValueError("Ambiguous submission requires named mapping review")
        card = cards.get_card(binding["card_id"]) if binding.get("card_id") else cards.ensure_adapter_card(adapter)
        # A theoretical match must be specific, never a broad 'Black' substring.
        if card["label"].casefold() not in (ADAPTERS[adapter]["label"].casefold(), (ADAPTERS[adapter]["label"]+" model").casefold()):
            raise ValueError("Card does not identify this exact registered model variant")
        issues = validate_binding(submission["path"], binding)
        if issues: raise ValueError("; ".join(issues))
        binding.update(submission_id=identifier, card_id=card["card_id"], card_revision=card["revision"],
                       card_snapshot_id=self.store.snapshot(card)["id"], created_at=now())
        result = self.store.put("binding", binding)
        self.store.put("submission", {**submission, "binding_id": result["id"], "state": "bound"}, identifier)
        return result

    def save_benchmark(self, payload):
        if not payload.get("confirmed_by"): raise ValueError("A named source/input confirmation is required")
        if not payload.get("evidence"): raise ValueError("Benchmark source evidence is required")
        adapter = payload.get("adapter")
        issues = requirements(adapter, payload.get("inputs", {}))
        output = payload.get("murex", {})
        if output.get("origin") != "murex" or not isinstance(output.get("value"), (int,float)):
            issues.append("A numeric Murex base valuation is required")
        for key in ("currency", "unit", "quotation_basis", "sign_convention"):
            if not output.get(key) or output[key] == "unresolved": issues.append(f"Resolve Murex {key}")
        if payload.get("validation_type", "base_valuation") != "base_valuation": issues.append("This workflow benchmarks base valuation only")
        result = {**payload, "validation_type": "base_valuation", "status": "blocked" if issues else "ready", "blockers": issues}
        result.pop("id", None)
        return self.store.put("benchmark", result, digest(result))

    def start(self, submission_id, benchmark_id):
        submission = self.store.get("submission", submission_id)
        binding = self.store.get("binding", submission["binding_id"])
        benchmark = self.store.get("benchmark", benchmark_id)
        job = self.store.put("job", {"state": "queued", "submission_id": submission_id, "binding_id": binding["id"],
            "benchmark_id": benchmark_id, "created_at": now(), "events": [], "deadline_seconds": 600})
        process = subprocess.Popen([sys.executable, __file__, "--worker", str(self.store.path.resolve()), job["id"]],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with self.lock: self.processes[job["id"]] = process
        def monitor():
            try: process.wait(timeout=600)
            except subprocess.TimeoutExpired:
                self.cancel(job["id"], "timed_out")
            finally:
                record = self.store.get("job",job["id"])
                if record["state"] in ("queued", "running"):
                    self.store.put("job", {**record, "state": "failed", "error": "Worker exited without a terminal result"}, job["id"])
                with self.lock: self.processes.pop(job["id"],None)
        threading.Thread(target=monitor,daemon=True).start()
        return job

    def cancel(self, identifier, state="cancelled"):
        with self.lock:
            process = self.processes.get(identifier)
            record = self.store.get("job",identifier)
            if record["state"] not in ("queued", "running"): return record
            if process and process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
                else: process.terminate()
                process.wait(timeout=10)
            return self.store.put("job", {**record,"state":state},identifier)

    def recover_interrupted(self):
        for job in self.store.list("job"):
            if job["state"] in ("queued", "running") and job["id"] not in self.processes:
                self.store.put("job",{**job,"state":"interrupted","error":"Server restarted; rerun explicitly."},job["id"])


def execute_job(store, identifier):
    started = time.monotonic()
    job = store.get("job",identifier)
    def event(message):
        current = store.get("job",identifier)
        if current["state"] in ("cancelled","timed_out"): raise ValueError("Job cancelled")
        store.put("job",{**current,"state":"running","events":[*current.get("events",[]),{"at":now(),"message":message}]},identifier)
    try:
        event("Validating the frozen submission binding and benchmark")
        submission = store.get("submission",job["submission_id"])
        binding = store.get("binding",job["binding_id"])
        benchmark = store.get("benchmark",job["benchmark_id"])
        card = store.get("card_snapshot",binding["card_snapshot_id"])["card"]
        adapter, inputs = binding["adapter"], benchmark["inputs"]
        blockers = list(benchmark.get("blockers",[]))
        if benchmark.get("status") != "ready": blockers.append("Benchmark is not ready")
        if benchmark.get("adapter") != adapter: blockers.append("Benchmark and submission use different model variants")
        blockers += requirements(adapter, inputs)
        blockers += validate_binding(submission["path"],binding,inputs)
        run = {"state":"blocked" if blockers else "running", "adapter":adapter,"inputs":inputs,"binding_id":binding["id"],
            "benchmark_id":benchmark["id"],"input_sha256":digest(inputs),"card_snapshot_id":binding["card_snapshot_id"],
            "murex":benchmark.get("murex"),"historical_independent":benchmark.get("historical_independent"),"blockers":blockers,"comparisons":[]}
        if not blockers:
            event("Pricing with QuantLib")
            run["framework"] = price({"adapter":adapter,"inputs":inputs}, timeout=min(120,600-(time.monotonic()-started)))
            run["comparisons"].append(compare(run["framework"],benchmark["murex"],benchmark.get("tolerance_policy")))
            event("Recalculating a disposable workbook copy")
            try:
                values = execute_workbook(submission["path"],binding,inputs,timeout=min(120,600-(time.monotonic()-started)))
                metadata = binding.get("output_measure",{})
                run["workbook"] = {**metadata,**values,"origin":"workbook"}
                run["comparisons"] += [compare(run["workbook"],run["framework"],benchmark.get("tolerance_policy")),compare(run["workbook"],benchmark["murex"],benchmark.get("tolerance_policy"))]
                run["state"] = "completed"
            except Exception as exc:
                run["state"] = "partial"
                run["blockers"].append(f"Workbook execution failed (no cached fallback): {exc}")
        result = store.put("pricing_run",run)
        report = store.put("report",{"template":"cash_flow_discount" if ADAPTERS[adapter]["family"]=="interest_rate_swap" else "black_scholes",
            "card_snapshot":card,"submission":{k:v for k,v in submission.items() if k != "formulas"},"run":result,"review_status":"Draft","created_at":now()})
        current = store.get("job",identifier)
        store.put("job",{**current,"state":run["state"],"run_id":result["id"],"report_id":report["id"]},identifier)
    except Exception as exc:
        current = store.get("job",identifier)
        if current["state"] not in ("cancelled","timed_out"):
            store.put("job",{**current,"state":"failed","error":str(exc)},identifier)


if __name__ == "__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--worker": execute_job(Store(sys.argv[2]),sys.argv[3])
