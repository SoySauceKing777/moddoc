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
import workbook_inference
from pricing_engine import ADAPTERS, FAMILY_TEMPLATES, compare, price, price_many, requirements
from workbook_execution import (ExcelUnavailable, inspect_workbook, validate_binding,
                                validate_binding_structure, validate_case_inputs,
                                execute_workbook)
from workbench_store import Store, digest, now

ROOT = Path(__file__).parent
ARTIFACTS = ROOT / "output" / "workbench"
ACTIVE_STATES = ("queued", "running")


def update_job(store, identifier, changes):
    """CAS job write: refused once the job has reached a terminal state, so a
    cancelled or interrupted job can never be resurrected by a stale writer."""
    def mutate(record):
        if record["state"] not in ACTIVE_STATES: raise ValueError("Job cancelled")
        return {**record, **(changes(record) if callable(changes) else changes)}
    return store.transact("job", identifier, mutate)


# Murex is no longer the only thing a case can be measured against: a developer
# submits their own declared outputs, and the source PDFs carry a second
# historical figure beside Murex. Legacy records keep their original keys
# because `benchmark_extract` writes them directly through `store.put` and a
# benchmark is immutable once written, so this is the single read path instead.
REFERENCE_LABELS = {"murex": "Murex"}
LEGACY_REFERENCE_KEYS = ("murex", "historical_independent")


def reference_label(origin):
    return REFERENCE_LABELS.get(origin, str(origin).replace("_", " "))


def reference_measures(benchmark):
    """Every reference figure on a benchmark, new shape or legacy, by origin."""
    found = {k: v for k, v in (benchmark.get("references") or {}).items() if v}
    for legacy in LEGACY_REFERENCE_KEYS:
        measure = benchmark.get(legacy)
        # `benchmark_extract` writes an explicit None when the PDF row had no
        # independent figure; that is an absent reference, not an empty one.
        if measure and legacy not in found:
            found[legacy] = measure
    return found


class Workflow:
    def __init__(self, database=None, artifacts=None, *, inference=None):
        self.store = Store(database)
        self.artifacts = Path(artifacts or ARTIFACTS)
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.processes = {}
        self.inference_threads = {}
        self.lock = threading.RLock()
        self.infer_model = inference or workbook_inference.infer

    def _inspect(self, path):
        inspection = inspect_workbook(path)
        if inspection['workbook_evidence']['truncated']:
            # Retrieve additional workbook evidence before committing to an incomplete reading.
            inspection = inspect_workbook(path, evidence_limit=6000, evidence_chars_limit=600000)
        return inspection

    def inspect_submission(self, path):
        inspection = self._inspect(path)
        return workbook_inference.apply_inference(inspection, self.infer_model(inspection, self.store))

    def upload(self, name, content, *, defer_inference=False):
        if Path(name).suffix.lower() != ".xlsx": raise ValueError("Only .xlsx submissions are supported")
        payload = base64.b64decode(content, validate=True)
        if len(payload)>50*1024*1024: raise ValueError("Upload exceeds 50 MB")
        identifier = uuid.uuid4().hex
        path = self.artifacts / (identifier + ".xlsx")
        path.write_bytes(payload)
        # A refused inspection must not strand its artifact on disk.
        try:
            if defer_inference:
                inspection = self._inspect(path)
                record = {**workbook_inference.pending_inference(inspection),
                          "original_name": Path(name).name, "path": str(path.resolve()), "created_at": now()}
                saved = self.store.put("submission", record, identifier)
                self._start_inference(identifier, inspection)
                return saved
            inspection = self.inspect_submission(path)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        record = {**inspection, "original_name": Path(name).name, "path": str(path.resolve()), "created_at": now()}
        self._attach_card(record)
        return self.store.put("submission", record, identifier)

    def _start_inference(self, identifier, inspection):
        """Run the agent decision off the HTTP thread; write it back only when
        the submission is still the one the decision was made about."""
        def work():
            try:
                applied = workbook_inference.apply_inference(inspection, self.infer_model(inspection, self.store))
            except Exception as exc:
                applied = workbook_inference.apply_inference(
                    inspection, {"error": f"Inference failed ({type(exc).__name__}: {exc})"[:300]})
            self._attach_card(applied)
            def merge(current):
                if current.get("binding_id") or current.get("state") != "inferring":
                    raise ValueError("Submission changed during inference")
                if current.get("workbook_sha256") != applied.get("workbook_sha256"):
                    raise ValueError("Workbook hash changed during inference")
                return {**current, **applied, "inspected_at": now()}
            try: self.store.transact("submission", identifier, merge)
            except (KeyError, ValueError): pass
        thread = threading.Thread(target=work, daemon=True)
        with self.lock: self.inference_threads[identifier] = thread
        thread.start()
        return thread

    def wait_for_inference(self, identifier, timeout=330):
        with self.lock: thread = self.inference_threads.get(identifier)
        if thread: thread.join(timeout)
        return self.store.get("submission", identifier)

    def _attach_card(self, record):
        """Enrich whatever model was inferred, established or presumed alike.

        A presumed identity is still an identity: the card it points at is the
        documentation the report is written from, and withholding it until the
        ambiguity clears would leave the reviewer nothing to review against.
        """
        record.pop("card_snapshot_id", None)
        if record.get("identity_basis") in ("established", "presumed") and record.get("adapter_candidates"):
            card = cards.ensure_adapter_card(record["adapter_candidates"][0])
            record["card_snapshot_id"] = self.store.snapshot(card)["id"]
        return record

    def reinspect(self, identifier, *, defer_inference=False):
        """Refresh an unbound upload after improvements to the inference rules."""
        submission = self.store.get("submission", identifier)
        if submission.get("binding_id"):
            raise ValueError("Bound submissions are frozen; upload a new revision")
        if defer_inference:
            inspection = self._inspect(submission["path"])
            if inspection["workbook_sha256"] != submission["workbook_sha256"]:
                raise ValueError("Workbook hash changed; upload a new revision")
            pending = workbook_inference.pending_inference(inspection)
            def hold(current):
                if current.get("binding_id"): raise ValueError("Bound submissions are frozen; upload a new revision")
                return {**current, **pending, "inspected_at": now()}
            record = self.store.transact("submission", identifier, hold)
            self._start_inference(identifier, inspection)
            return record
        inspection = self.inspect_submission(submission["path"])
        if inspection["workbook_sha256"] != submission["workbook_sha256"]:
            raise ValueError("Workbook hash changed; upload a new revision")
        record = {**submission, **inspection, "inspected_at": now()}
        self._attach_card(record)
        with self.lock:
            if self.store.get("submission", identifier).get("binding_id"):
                raise ValueError("Submission was bound during inference; upload a new revision")
            return self.store.put("submission", record, identifier)

    def bind(self, identifier, payload):
        with self.lock:
            return self._bind(identifier, payload)

    def _bind(self, identifier, payload):
        submission = self.store.get("submission", identifier)
        binding = {**payload, "workbook_sha256": submission["workbook_sha256"]}
        if not binding.get("adapter") and len(submission.get("adapter_candidates", [])) == 1:
            binding["adapter"] = submission["adapter_candidates"][0]
        adapter = binding.get("adapter")
        if adapter not in ADAPTERS: raise ValueError("Unsupported adapter")
        # Only an identity the mathematics settled binds unattended. A presumed
        # one executes and reports, but a person puts their name to it first.
        if not binding.get("reviewed_by") and submission["state"] != "identified":
            raise ValueError("A presumed or unresolved identity requires named mapping review")
        card = cards.get_card(binding["card_id"]) if binding.get("card_id") else cards.ensure_adapter_card(adapter)
        # A theoretical match must be specific, never a broad 'Black' substring.
        if card["label"].casefold() not in cards.adapter_card_names(adapter):
            raise ValueError("Card does not identify this exact registered model variant")
        axis = binding.get("case_axis") or {}
        if axis and not binding.get("reviewed_by"):
            # The declared outputs are the developer's own claim. Someone puts
            # their name to running against them, exactly as `save_benchmark`
            # requires a named confirmation for a figure off a PDF.
            raise ValueError("A case table requires a named mapping review")
        for name, kind in (("declared_measure", axis.get("declared")),
                           ("output_measure", binding.get("output_cells"))):
            if not kind: continue
            measure = binding.get(name) or {}
            unresolved = [k for k in ("currency", "unit", "quotation_basis", "sign_convention")
                          if not measure.get(k) or measure[k] == "unresolved"]
            # Without this every comparison blocks on "Unaligned currency" and
            # the run produces nothing while looking like it ran.
            if unresolved: raise ValueError(f"{name}: resolve {', '.join(unresolved)}")
        issues = validate_binding(submission["path"], binding)
        if issues: raise ValueError("; ".join(issues))
        binding.update(submission_id=identifier, card_id=card["card_id"], card_revision=card["revision"],
                       card_snapshot_id=self.store.snapshot(card)["id"], created_at=now(),
                       inference=submission.get("inference"),
                       identity_basis=submission.get("identity_basis", "none"),
                       inferred_model_name=submission.get("inferred_model_name"))
        binding["case_benchmark_ids"] = [c["id"] for c in self.materialise_cases(submission, binding)]
        result = self.store.put("binding", binding)
        self.store.put("submission", {**submission, "binding_id": result["id"], "state": "bound"}, identifier)
        return result

    def materialise_cases(self, submission, binding):
        """Turn the workbook's own case rows into benchmark records.

        A benchmark already is "inputs + a reference figure + evidence + why it
        cannot run", which is exactly what a developer's case is. Reusing the
        kind inherits `requirements()` gating and content-addressed identity,
        so re-uploading the same workbook re-derives the same case ids instead
        of piling up duplicates.
        """
        table = (submission.get("case_table") or {})
        axis, saved = binding.get("case_axis") or {}, []
        if not axis or not table.get("rows"): return saved
        for row in table["rows"]:
            inputs = {**binding.get("conventions", {}), **row["values"]}
            evidence = {"source": "submission_case_table",
                        # The artifact path carries a fresh uuid per upload, so
                        # the hash is what keeps a re-upload's ids stable.
                        "workbook_sha256": binding["workbook_sha256"],
                        "sheet": table["sheet"], "header_row": table["header_row"],
                        "row": row["row"], "columns": dict(table["columns"]),
                        "declared_column": table["declared_column"]}
            payload = {"confirmed_by": binding["reviewed_by"], "evidence": evidence,
                       "adapter": binding["adapter"], "model_key": ADAPTERS[binding["adapter"]]["family"],
                       "trade_id": row.get("trade_id"), "case_label": row["label"],
                       "inputs": inputs, "source_blockers": row["blockers"],
                       "tolerance_policy": binding.get("tolerance_policy")}
            if row["declared"] is not None:
                payload["references"] = {"declared": {**binding["declared_measure"],
                                                      "origin": "declared", "value": row["declared"]}}
            saved.append(self.save_benchmark(payload))
        return saved

    def save_benchmark(self, payload):
        if not payload.get("confirmed_by"): raise ValueError("A named source/input confirmation is required")
        if not payload.get("evidence"): raise ValueError("Benchmark source evidence is required")
        adapter = payload.get("adapter")
        # A row the extractor could not read whole stays unreadable here. Its
        # own complaint travels with it rather than being re-derived.
        issues = list(payload.get("source_blockers") or [])
        issues += requirements(adapter, payload.get("inputs", {}))
        references = reference_measures(payload)
        if not references: issues.append("At least one reference measure is required")
        for origin, output in sorted(references.items()):
            label = reference_label(origin)
            if output.get("origin") != origin or not isinstance(output.get("value"), (int,float)):
                issues.append(f"A numeric {label} base valuation is required")
            for key in ("currency", "unit", "quotation_basis", "sign_convention"):
                if not output.get(key) or output[key] == "unresolved": issues.append(f"Resolve {label} {key}")
        if payload.get("validation_type", "base_valuation") != "base_valuation": issues.append("This workflow benchmarks base valuation only")
        result = {**payload, "validation_type": "base_valuation", "status": "blocked" if issues else "ready", "blockers": issues}
        result.pop("id", None)
        return self.store.put("benchmark", result, digest(result))

    def start(self, submission_id, benchmark_id):
        submission = self.store.get("submission", submission_id)
        if not submission.get("binding_id"): raise ValueError("Submission is not bound; bind it before starting a run")
        binding = self.store.get("binding", submission["binding_id"])
        # One id or many. A submission that carries its own case table runs all
        # of them as one job, because twenty cases are one validation of one
        # model, not twenty reports.
        benchmark_ids = list(benchmark_id) if isinstance(benchmark_id, (list, tuple)) else [benchmark_id]
        if not benchmark_ids: raise ValueError("At least one benchmark case is required")
        for one in benchmark_ids: self.store.get("benchmark", one)
        # The budget scales with the work, and is now read where it is spent -
        # it was written here and then ignored by three hardcoded 600s.
        deadline = min(3600, 300 + 30 * len(benchmark_ids))
        job = self.store.put("job", {"state": "queued", "submission_id": submission_id, "binding_id": binding["id"],
            "benchmark_id": benchmark_ids[0], "benchmark_ids": benchmark_ids,
            "created_at": now(), "events": [], "deadline_seconds": deadline})
        return self._launch_job(job)

    def analyse(self, submission_id, *, reviewed_by=None):
        """Documentation and applicable tests require a submission, not a benchmark."""
        submission = self.store.get('submission', submission_id)
        if submission.get('state') == 'inferring':
            raise ValueError('Model inference is still running; retry when the submission settles')
        if not submission.get('specification'):
            # Never silently run a minutes-long agent call on the caller's
            # thread; reinspection is its own explicit, deferrable action.
            raise ValueError('Submission has no specification; run reinspect and retry')
        with self.lock:
            running = next((j for j in self.store.list('job')
                            if j.get('mode') == 'analysis' and j.get('submission_id') == submission_id
                            and j['state'] in ACTIVE_STATES), None)
            if running:
                raise ValueError(f"An analysis of this submission is already {running['state']} (job {running['id']})")
            job = self.store.put('job', {'state':'queued','mode':'analysis','submission_id':submission_id,
                                        'reviewed_by':reviewed_by,'artifact_dir':str(self.artifacts.resolve()),
                                        'created_at':now(),'events':[],'deadline_seconds':900})
        return self._launch_job(job)

    def _launch_job(self, job):
        deadline = job['deadline_seconds']
        # The worker's stderr is the only witness to a crash before its first
        # store write; DEVNULL made every such crash "exited without a result".
        logs = self.artifacts / "jobs"
        logs.mkdir(parents=True, exist_ok=True)
        log_path = logs / f"{job['id']}.stderr.log"
        with open(log_path, "w", encoding="utf-8") as stderr_log:
            process = subprocess.Popen([sys.executable, __file__, "--worker", str(self.store.path.resolve()), job["id"]],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr_log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with self.lock: self.processes[job["id"]] = process
        try:
            job = self.store.transact("job", job["id"], lambda record: {**record, "worker_pid": process.pid})
        except (KeyError, ValueError): pass
        def monitor():
            try: process.wait(timeout=deadline)
            except subprocess.TimeoutExpired:
                self.cancel(job["id"], "timed_out")
            finally:
                tail = ""
                try: tail = log_path.read_text(encoding="utf-8", errors="replace").strip()[-2000:]
                except OSError: pass
                with self.lock:
                    try:
                        update_job(self.store, job["id"], {"state": "failed",
                            "error": "Worker exited without a terminal result" + (f": {tail}" if tail else "")})
                    except (KeyError, ValueError): pass
                    self.processes.pop(job["id"], None)
        threading.Thread(target=monitor,daemon=True).start()
        return job

    def cancel(self, identifier, state="cancelled"):
        with self.lock:
            process = self.processes.get(identifier)
            record = self.store.get("job",identifier)
            if record["state"] not in ACTIVE_STATES: return record
            confirmed = True
            if process and process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
                else: process.terminate()
                try: process.wait(timeout=10)
                except subprocess.TimeoutExpired: confirmed = False
            changes = {"state": state}
            if not confirmed: changes["error"] = "Cancellation signalled; the worker did not confirm exit within 10 seconds"
            try: return update_job(self.store, identifier, changes)
            except (KeyError, ValueError): return self.store.get("job", identifier)

    def recover_interrupted(self):
        from workbook_execution import sweep_excel_leftovers
        for job in self.store.list("job"):
            if job["state"] in ACTIVE_STATES and job["id"] not in self.processes:
                self._kill_recorded_worker(job)
                try:
                    update_job(self.store, job["id"], {"state": "interrupted", "error": "Server restarted; rerun explicitly."})
                except (KeyError, ValueError): pass
        sweep_excel_leftovers()

    def _kill_recorded_worker(self, job):
        """Kill only the PID this service recorded, and only when it is still
        a Python worker - never a scan of the process table."""
        pid = job.get("worker_pid")
        if not pid or os.name != "nt": return
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                capture_output=True, text=True)
        if "python" in (listed.stdout or "").lower():
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


# Which measure is compared against which, in order. Direction matters: the
# relative difference divides by the reference. `framework vs declared` is the
# claim a developer's own submission makes; `framework vs historical_independent`
# has been captured on every benchmark since day one and never once compared.
COMPARISON_PAIRS = (
    ("framework", "murex"),
    ("framework", "historical_independent"),
    ("framework", "declared"),
    ("workbook", "framework"),
    ("workbook", "murex"),
    ("declared", "murex"),
    ("declared", "historical_independent"),
)


def execute_job(store, identifier):
    if store.get('job', identifier).get('mode') == 'analysis':
        return execute_analysis_job(store, identifier)
    started = time.monotonic()
    job = store.get("job", identifier)
    budget = job.get("deadline_seconds") or 600
    def remaining(): return max(1, budget - (time.monotonic() - started))
    def check_cancelled():
        if store.get("job", identifier)["state"] not in ACTIVE_STATES: raise ValueError("Job cancelled")
    def event(message):
        update_job(store, identifier, lambda record: {"state": "running",
            "events": [*record.get("events", []), {"at": now(), "message": message}]})
    try:
        event("Validating the frozen submission binding and benchmark")
        submission = store.get("submission", job["submission_id"])
        binding = store.get("binding", job["binding_id"])
        card = store.get("card_snapshot", binding["card_snapshot_id"])["card"]
        adapter = binding["adapter"]
        benchmark_ids = job.get("benchmark_ids") or [job["benchmark_id"]]
        benchmarks = [store.get("benchmark", i) for i in benchmark_ids]
        # One structural check for the whole job. It re-walks every cell of the
        # workbook, so running it per case would walk a 50 MB file twenty times.
        run_blockers = validate_binding_structure(submission["path"], binding)

        cases = []
        for position, benchmark in enumerate(benchmarks, 1):
            inputs = benchmark["inputs"]
            blockers = list(benchmark.get("blockers", []))
            if benchmark.get("status") != "ready": blockers.append("Benchmark is not ready")
            if benchmark.get("adapter") != adapter: blockers.append("Benchmark and submission use different model variants")
            blockers += requirements(adapter, inputs)
            blockers += validate_case_inputs(binding, inputs)
            # The benchmark already carries what `requirements` would say again;
            # a reviewer reading "Missing input: volatility" twice learns
            # nothing the second time. Order is the order it was discovered in.
            blockers = list(dict.fromkeys(blockers))
            cases.append({"case_id": benchmark["id"], "position": position,
                          "label": benchmark.get("case_label") or benchmark.get("trade_id") or f"Case {position}",
                          "benchmark_id": benchmark["id"], "inputs": inputs, "input_sha256": digest(inputs),
                          "measures": reference_measures(benchmark), "tolerance_policy": benchmark.get("tolerance_policy"),
                          "comparisons": [], "blockers": blockers,
                          "state": "blocked" if (blockers or run_blockers) else "running"})

        eligible = [c for c in cases if c["state"] != "blocked"]
        if eligible:
            check_cancelled()
            event(f"Pricing {len(eligible)} case(s) with QuantLib")
            priced = price_many([{"adapter": adapter, "inputs": c["inputs"]} for c in eligible],
                                timeout=min(240, remaining()))
            for case, result in zip(eligible, priced):
                # A failure on one case is that case's own blocker. It never
                # costs the others their result and is never substituted for.
                if "error" in result:
                    case["blockers"].append(f"Pricing failed: {result['error']}")
                    case["state"] = "blocked"
                else:
                    case["measures"]["framework"] = result

        # Excel recalculates the one mapped trade. A case table varies inputs
        # per row while `input_cells` addresses one absolute cell, so for a case
        # table the workbook origin is simply absent rather than guessed at.
        recalculable = [c for c in cases if c["state"] == "running" and "framework" in c["measures"]]
        if len(cases) == 1 and binding.get("output_cells") and recalculable:
            case = recalculable[0]
            check_cancelled()
            event("Recalculating a disposable workbook copy")
            try:
                values = execute_workbook(submission["path"], binding, case["inputs"], timeout=min(120, remaining()))
                case["measures"]["workbook"] = {**binding.get("output_measure", {}), **values, "origin": "workbook"}
            except ExcelUnavailable as exc:
                case["state"] = "partial"
                case["blockers"].append(f"Environment: workbook execution unavailable, rerun when resolved: {exc}")
            except Exception as exc:
                case["state"] = "partial"
                case["blockers"].append(f"Workbook execution failed (no cached fallback): {exc}")

        for case in cases:
            check_cancelled()
            measures = case["measures"]
            case["comparisons"] = [{**compare(measures[a], measures[b], case["tolerance_policy"]),
                                    "case_id": case["case_id"], "case_label": case["label"]}
                                   for a, b in COMPARISON_PAIRS if a in measures and b in measures]
            if case["state"] == "running":
                case["state"] = "completed" if case["comparisons"] else "blocked"
            if case["state"] == "blocked" and not case["blockers"]:
                case["blockers"].append("No comparable pair of measures for this case")
            case.pop("tolerance_policy", None)

        states = [c["state"] for c in cases]
        summary = {"total": len(cases), "completed": states.count("completed"),
                   "partial": states.count("partial"), "blocked": states.count("blocked")}
        state = ("blocked" if run_blockers or summary["completed"] + summary["partial"] == 0
                 else "completed" if summary["completed"] == summary["total"] else "partial")
        run = {"state": state, "adapter": adapter, "binding_id": binding["id"],
               "benchmark_ids": benchmark_ids, "benchmark_id": benchmark_ids[0],
               "card_snapshot_id": binding["card_snapshot_id"], "cases": cases,
               "case_set_sha256": digest([c["input_sha256"] for c in cases]),
               "case_summary": summary, "blockers": run_blockers,
               "comparisons": [c for case in cases for c in case["comparisons"]]}
        if len(cases) == 1:
            # The single-case shape every existing reader still expects.
            # Mirrored only here: a flat `inputs` showing case 1 of 20 without
            # saying so is exactly the claim this workflow exists to refuse.
            only = cases[0]
            run.update(inputs=only["inputs"], input_sha256=only["input_sha256"],
                       blockers=run_blockers + only["blockers"])
            for origin in ("framework", "workbook", "murex", "historical_independent", "declared"):
                if origin in only["measures"]: run[origin] = only["measures"][origin]
        result = store.put("pricing_run", run)
        report = store.put("report", {"template": FAMILY_TEMPLATES.get(ADAPTERS[adapter]["family"], "generic_model"),
            "card_snapshot": card, "submission": {k: v for k, v in submission.items() if k != "formulas"}, "run": result,
            # Who signed off the mapping belongs in the report, not only in the
            # binding: a presumed identity is only as good as its named reviewer.
            "binding": {k: binding.get(k) for k in ("reviewed_by", "adapter", "identity_basis",
                                                    "inferred_model_name", "card_revision")},
            "review_status": "Draft", "created_at": now()})
        update_job(store, identifier, {"state": run["state"], "run_id": result["id"], "report_id": report["id"]})
    except Exception as exc:
        try:
            update_job(store, identifier, {"state": "failed", "error": str(exc) or type(exc).__name__})
        except (KeyError, ValueError):
            pass  # already terminal; never displace a cancellation or timeout verdict


def execute_analysis_job(store, identifier):
    """Always record a substantive report; blocked numerical checks remain visible."""
    from model_validation import run_validation
    from model_documentation import build_documentation
    from report_templates import export_pdf
    from workbook_specification import flatten_inputs
    def event(message):
        update_job(store, identifier, lambda record: {'state': 'running',
            'events': [*record.get('events', []), {'at': now(), 'message': message}]})
    try:
        job=store.get('job',identifier)
        submission=store.get('submission',job['submission_id'])
        event('Checking frozen workbook evidence and the extracted model specification')
        actual=inspect_workbook(submission['path'])
        if actual['workbook_sha256'] != submission['workbook_sha256']: raise ValueError('Workbook hash changed; upload a new revision')
        spec=submission['specification']
        scalar_cells={k:{'sheet':v['sheet'],'cell':v['cell'],'scale':v.get('scale',1)}
                      for k,v in submission.get('suggested_inputs',{}).items()
                      if k in spec['inputs'] and v.get('sheet') and not v.get('derived')}
        structured=[{k:v[k] for k in ('path','sheet','range')}
                    for v in spec['provenance'].values() if v.get('path')]
        binding={'adapter':spec['adapter'],'workbook_sha256':submission['workbook_sha256'],
                 'input_cells':scalar_cells,'structured_cells':structured,'output_cells':spec['outputs'],
                 'conventions':spec['inputs'],'output_measure':spec['output_measure']}
        event('Executing static, independent-pricing, Excel and model-behaviour tests')
        def recalculate(values):
            return execute_workbook(submission['path'],binding,values,timeout=120)
        validation=run_validation(submission,execute_excel=recalculate,reviewed_by=job.get('reviewed_by'))
        event('Writing model methodology, input provenance, test results and findings')
        card=store.get('card_snapshot',submission['card_snapshot_id'])['card'] if submission.get('card_snapshot_id') else {}
        documentation=build_documentation(submission,validation,card)
        if job.get('reviewed_by'): documentation['governance']['reviewed_by']=job['reviewed_by']
        run=store.put('pricing_run',{'mode':'analysis','state':validation['state'],'adapter':spec['adapter'],
                                    'inputs':spec['inputs'],'validation':validation,'comparisons':[],
                                    'blockers':spec['input_issues'],'framework':validation['outputs'].get('base',{})})
        report=store.put('report',{'template':'model_validation','documentation':documentation,'run':run,
                                 'submission':{k:v for k,v in submission.items() if k not in ('formulas','workbook_evidence')},
                                 'review_status':'Draft','created_at':now()})
        event('Rendering and exporting the validation PDF')
        target=Path(job['artifact_dir'])/(report['id']+'.pdf')
        # The report and run records above are already the deliverable; a
        # broken PDF exporter (missing browser, locked file) must not turn a
        # finished analysis into a failed job. The gap is recorded instead,
        # and the preview endpoint still renders the same snapshot.
        pdf_error=None
        try: export_pdf(report,target)
        except Exception as exc: pdf_error=f"{type(exc).__name__}: {exc}"[:500]
        update_job(store, identifier, {'state':'completed','run_id':run['id'],'report_id':report['id'],
                                       'pdf_path':None if pdf_error else str(target),'pdf_error':pdf_error,
                                       'validation_state':validation['state']})
        store.transact('submission', submission['id'], lambda latest: {**latest,
            'latest_report_id':report['id'],
            'stages':{**latest.get('stages',{}),'documentation':documentation['completeness']['technical'],
                      'validation':validation['state'],
                      'pdf':f'failed: {pdf_error}' if pdf_error else 'generated'}})
    except Exception as exc:
        try:
            update_job(store, identifier, {'state':'failed','error':str(exc) or type(exc).__name__})
        except (KeyError, ValueError):
            pass  # already terminal; never displace a cancellation or timeout verdict


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        # A crash before the first store write (locked database, import fault,
        # missing record) must leave its traceback on stderr, where the
        # monitor's failure message picks it up.
        try:
            execute_job(Store(sys.argv[2]), sys.argv[3])
        except Exception:
            import traceback
            traceback.print_exc()
            sys.exit(1)
