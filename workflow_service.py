"""Local end-to-end submission service with persistent, cancellable jobs."""
from __future__ import annotations
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from pathlib import Path
import model_cards as cards
import model_graph as mg
import model_schema as ms
import pricing_recipes as recipes
import workbook_inference
from pricing_engine import ADAPTERS, FAMILY_TEMPLATES, HAND_WRITTEN, compare, price, price_many, requirements
from workbook_execution import (ExcelUnavailable, WORKBOOK_SUFFIXES, WorkbookNoValue, inspect_workbook, validate_binding,
                                validate_binding_structure, validate_case_inputs,
                                execute_workbook)
from workbench_store import MissingRecord, Store, digest, now

ROOT = Path(__file__).parent
ARTIFACTS = ROOT / "output" / "workbench"
ACTIVE_STATES = ("queued", "running")


def resolve_card(submission, *, create):
    """The knowledge-graph card that documents a submission, and how it was found.

    Returns (card, link) where link is {basis, label, uri, linked_by,
    linked_at}. An executable identity resolves through its adapter: the
    reviewer's explicit link first, then an exact name, then (only when
    `create`) a provisional placeholder. A model no adapter implements is
    resolved by the agent's model name, identity tiers only.
    """
    adapter = (submission.get("adapter_candidates") or [None])[0]
    card = basis = None
    if submission.get("identity_basis") in ("established", "presumed") and adapter:
        card, basis = cards.card_for_adapter(adapter, create=create)
    elif submission.get("inferred_model_name"):
        card = cards.card_for_model_name(submission["inferred_model_name"])
        basis = "model_name" if card else None
    if not card:
        return None, None
    link = next((l for l in card.get("pricing_links") or [] if l["adapter"] == adapter), {})
    return card, {"basis": basis, "label": card.get("label"), "uri": card.get("model_uri"),
                  "revision": card.get("revision"), "partition": card.get("partition"),
                  "linked_by": link.get("linked_by"), "linked_at": link.get("linked_at")}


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


# A feed provenance tag as market_feed.Observation.source() writes it into the
# template's `source` column: feed:<provider>:<identifier>@<when>. Identifiers
# carry spaces and slashes ("ECB USD/ZAR", "Jibar - 3 months") but never "@".
FEED_TAG = re.compile(r"feed:(\w+):([^@]+)@(\S+)")


def _feed_references(raw, snapshots, known_cases):
    """The feed tags in an uploaded market-data file's `source` column, per
    case; the sha256 of every stored snapshot they cite; and an issue for a
    tag no stored snapshot holds. `market_data.parse` does not read `source`,
    so the tags are read from the file itself and the parsed record is as it
    always was."""
    import io
    from openpyxl import load_workbook
    try:
        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        rows = list(book["Cases"].iter_rows(values_only=True)) if "Cases" in book.sheetnames else []
    except Exception:       # noqa: BLE001 - parse() already said what is wrong with the file
        return {}, [], []
    if not rows: return {}, [], []
    header = {h: i for i, h in enumerate(rows[0]) if isinstance(h, str)}
    if "source" not in header or "case_id" not in header: return {}, [], []
    held = {}               # "provider:identifier@when" -> the snapshot that holds it
    for s in snapshots:
        try: observations = json.loads(s.get("json") or "{}").get("observations") or []
        except json.JSONDecodeError: observations = []
        for o in observations:
            when = o.get("observed_at") or o.get("as_of_date") or "time unknown"
            held.setdefault(f"{o.get('provider')}:{o.get('identifier')}@{when}", s.get("sha256"))
    sources, cited, issues = {}, set(), set()
    for row in rows[2:]:    # row 1 is the keys, row 2 the help text
        case_id = row[header["case_id"]] if header["case_id"] < len(row) else None
        text = row[header["source"]] if header["source"] < len(row) else None
        if not case_id or str(case_id) not in known_cases or not text: continue
        tags = FEED_TAG.findall(str(text))
        if not tags: continue
        sources[str(case_id)] = str(text)
        for provider, identifier, when in tags:
            sha = held.get(f"{provider}:{identifier}@{when}")
            if sha: cited.add(sha)
            else: issues.add(f"{case_id}: source cites a feed snapshot this run does not hold "
                             f"(feed:{provider}:{identifier}@{when})")
    return sources, sorted(cited), sorted(issues)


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

    def inspect_submission(self, path, extra=None):
        """Inspect and identify on this thread. `extra` carries a reviewer's
        guidance and budget into the identification request."""
        inspection = {**self._inspect(path), **(extra or {})}
        applied = workbook_inference.apply_inference(inspection, self.infer_model(inspection, self.store))
        applied.pop("inference_budget_usd", None)
        return applied

    def upload(self, name, content, *, defer_inference=False, auto_analyse=False, submission_type="model",
               note=None, submitted_by=None):
        """Store and inspect a workbook. With `auto_analyse`, an identity the
        mathematics established goes straight on to validation; a presumed,
        unsupported or failed one stops and waits for the reviewer, because a
        report on an identity nobody settled documents nothing.

        `submission_type="evidence"` says up front that the workbook records
        system tests - Murex did the calculating - so no model is looked for:
        it is read as test cases instead (`evidence_intake`).

        `note` is what the submitter typed with the workbook ("the swap is on
        Trade", "B7 is the forward"). On a model workbook it is the first
        reviewer guidance the identification agent reads, exactly as a later
        Re-identify would add it, so the first reading already follows it. It
        is signed: a note without the submitter's name is refused."""
        if submission_type not in ("model", "evidence"): raise ValueError("submission_type is model or evidence")
        if not isinstance(note or "", str) or not isinstance(submitted_by or "", str):
            raise ValueError("The note and the submitter's name must be text")
        note = (note or "").strip() or None
        submitted_by = (submitted_by or "").strip() or None
        if note and len(note) > 2000: raise ValueError("The note must be at most 2000 characters")
        if note and not submitted_by: raise ValueError("Put your name to the note; guidance to the agent is signed")
        signed = {"by": submitted_by, "text": note, "at": now()} if note else None
        # Only when there is a note: a request without guidance stays
        # byte-identical, so every cached decision for it is still found.
        extra = {"reviewer_guidance": [{**signed, "source": "submission"}]} if signed else {}
        suffix = Path(name).suffix.lower()
        if suffix not in WORKBOOK_SUFFIXES: raise ValueError("Only .xlsx or .xlsm submissions are supported")
        payload = base64.b64decode(content, validate=True)
        if len(payload)>50*1024*1024: raise ValueError("Upload exceeds 50 MB")
        identifier = uuid.uuid4().hex
        # The artifact keeps the submission's extension; Excel judges a
        # package by it and refuses a macro-enabled one named .xlsx.
        path = self.artifacts / (identifier + suffix)
        path.write_bytes(payload)
        # A refused inspection must not strand its artifact on disk.
        try:
            if submission_type == "evidence":
                return self._upload_evidence(identifier, name, path, note=signed)
            hint = self._evidence_hint(path)
            if defer_inference:
                inspection = {**self._inspect(path), **extra}
                record = {**workbook_inference.pending_inference(inspection), "evidence_hint": hint,
                          "original_name": Path(name).name, "path": str(path.resolve()), "created_at": now(),
                          **({"submission_note": signed} if signed else {})}
                saved = self.store.put("submission", record, identifier)
                self._start_inference(identifier, inspection, auto_analyse=auto_analyse)
                return saved
            inspection = self.inspect_submission(path, extra)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        record = {**inspection, "evidence_hint": hint, "original_name": Path(name).name, "path": str(path.resolve()),
                  "created_at": now(), **({"submission_note": signed} if signed else {})}
        self._attach_card(record)
        saved = self.store.put("submission", record, identifier)
        self._record_identification(saved)
        if self._check_reading(identifier, auto_analyse=auto_analyse) is None:
            return saved
        return self.store.get("submission", identifier)

    @staticmethod
    def _evidence_hint(path):
        """Does a workbook uploaded as a model look like system-test evidence?
        Test-case blocks with screenshots inside them. Deterministic and free;
        it only changes what the run suggests, never what it does."""
        import zipfile
        import evidence_intake
        try:
            # No pictures, no screenshots: most model workbooks stop here, unparsed.
            with zipfile.ZipFile(path) as archive:
                if not any(n.startswith("xl/media/") for n in archive.namelist()): return None
            parsed = evidence_intake.parse(path)
        except Exception:
            return None
        cases = [c for c in parsed["cases"] if c["images"]]
        if not cases: return None
        return {"cases": len(parsed["cases"]), "with_screenshots": len(cases), "images": parsed["images"],
                "products": parsed["products"]}

    def _upload_evidence(self, identifier, name, path, note=None):
        """Inspect for safety, then read test cases; no identification agent.
        A prompt submitted with it is recorded, shown, and given to the
        screenshot reader when the cases are read."""
        import evidence_intake
        inspection = self._inspect(path)
        evidence = evidence_intake.parse(path)
        record = {**inspection, "submission_type": "evidence", "evidence": evidence,
                  "state": "evidence", "identity_basis": "none", "inferred_model_name": None,
                  "adapter_candidates": [], "inference": None, "pricing_readiness": "blocked",
                  "pricing_blockers": [], "original_name": Path(name).name, "path": str(path.resolve()),
                  "created_at": now(), **({"submission_note": note} if note else {})}
        return self.store.put("submission", record, identifier)

    def _start_inference(self, identifier, inspection, *, auto_analyse=False, requested_by=None, analyse_as=None):
        """Run the agent decision off the HTTP thread; write it back only when
        the submission is still the one the decision was made about. The
        reading check follows on the same thread, and only a reading it did
        not hold goes on to validation (`_check_reading`)."""
        budget = inspection.get("inference_budget_usd")
        def work():
            try:
                applied = workbook_inference.apply_inference(inspection, self.infer_model(inspection, self.store))
            except Exception as exc:
                applied = workbook_inference.apply_inference(
                    inspection, {"error": f"Inference failed ({type(exc).__name__}: {exc})"[:300]})
            # A raised budget is for the one identification it was asked for;
            # a plain retry later goes back to the default.
            applied.pop("inference_budget_usd", None)
            self._attach_card(applied)
            def merge(current):
                if current.get("binding_id") or current.get("state") != "inferring":
                    raise ValueError("Submission changed during inference")
                if current.get("workbook_sha256") != applied.get("workbook_sha256"):
                    raise ValueError("Workbook hash changed during inference")
                # A check of, or a choice between, the previous readings says nothing about this one.
                kept = {k: v for k, v in current.items() if k not in ("reading_check", "reading_choice")}
                return {**kept, **applied, "inspected_at": now()}
            try: merged = self.store.transact("submission", identifier, merge)
            except (KeyError, ValueError): return
            self._record_identification(merged, author=requested_by, budget_usd=budget)
            self._check_reading(identifier, auto_analyse=auto_analyse, analyse_as=analyse_as)
        thread = threading.Thread(target=work, daemon=True)
        with self.lock: self.inference_threads[identifier] = thread
        thread.start()
        return thread

    def _record_identification(self, submission, *, author=None, budget_usd=None):
        """Keep what this identification said, so a later re-identification
        does not overwrite the conversation that led to it."""
        import workflow_threads
        item = workflow_threads.identification_item(submission)
        if item.get("state") == "pending": return None
        return self.store.put("thread_message", {"submission_id": submission["id"], "kind": "identification",
                                                 "author": author, "budget_usd": budget_usd, "item": item,
                                                 "created_at": now()})

    def wait_for_inference(self, identifier, timeout=330):
        with self.lock: thread = self.inference_threads.get(identifier)
        if thread: thread.join(timeout)
        return self.store.get("submission", identifier)

    def _attach_card(self, record):
        """Enrich whatever model was inferred, established or presumed alike.

        A presumed identity is still an identity: the card it points at is the
        documentation the report is written from, and withholding it until the
        ambiguity clears would leave the reviewer nothing to review against.
        A model no adapter implements is looked up in the knowledge graph by
        the name the agent gave it, so research on it still documents it.
        """
        record.pop("card_snapshot_id", None)
        record.pop("card_link", None)
        card, link = resolve_card(record, create=True)
        if card:
            record["card_snapshot_id"] = self.store.snapshot(card)["id"]
            record["card_link"] = link
        return record

    def reinspect(self, identifier, *, defer_inference=False, guidance=None, requested_by=None, budget_usd=None,
                  guidance_source=None, analyse_after=False):
        """Refresh an unbound upload after improvements to the inference rules,
        or ask again with a named reviewer's correction and/or a larger budget.

        Guidance accumulates on the submission: each re-identification sees
        every correction made so far, in order, with who made it.

        `guidance_source="reading_check"` marks guidance the framework measured
        rather than a person wrote (`retry_reading`); `analyse_after` lets a
        reading the check confirms go on to validation under the requester.
        """
        submission = self.store.get("submission", identifier)
        if submission.get("binding_id"):
            raise ValueError("Bound submissions are frozen; upload a new revision")
        if submission.get("state") == "inferring":
            raise ValueError("Identification is already running; wait for it to finish")
        if any(j.get("submission_id") == identifier and j.get("mode") == "analysis" and j["state"] in ACTIVE_STATES
               for j in self.store.list("job")):
            raise ValueError("A validation of this submission is running; wait for it to finish or cancel it first")
        if not isinstance(guidance or "", str) or not isinstance(requested_by or "", str):
            raise ValueError("Guidance and the reviewer's name must be text")
        guidance = (guidance or "").strip() or None
        requested_by = (requested_by or "").strip() or None
        if guidance and len(guidance) > 2000: raise ValueError("Guidance must be at most 2000 characters")
        if (guidance or budget_usd is not None) and not requested_by:
            raise ValueError("A named reviewer is required to correct the identification or raise its budget")
        extra = {"reviewer_guidance": list(submission.get("reviewer_guidance") or [])}
        if guidance:
            extra["reviewer_guidance"].append({"by": requested_by, "text": guidance, "at": now(),
                                               **({"source": guidance_source} if guidance_source else {})})
        if budget_usd is not None:
            extra["inference_budget_usd"] = budget_usd
            workbook_inference.budget_override(extra)       # refuses a budget outside (0, 5]
        if not extra["reviewer_guidance"]: del extra["reviewer_guidance"]
        def note_correction():
            if guidance or budget_usd is not None:
                self.store.put("thread_message", {"submission_id": identifier, "kind": "correction", "author": requested_by,
                                                  "text": guidance, "budget_usd": budget_usd, "created_at": now(),
                                                  **({"source": guidance_source} if guidance_source else {})})
        analyse_as = requested_by if analyse_after else None
        if defer_inference:
            inspection = {**self._inspect(submission["path"]), **extra}
            if inspection["workbook_sha256"] != submission["workbook_sha256"]:
                raise ValueError("Workbook hash changed; upload a new revision")
            pending = workbook_inference.pending_inference(inspection)
            pending.pop("inference_budget_usd", None)
            def hold(current):
                if current.get("binding_id"): raise ValueError("Bound submissions are frozen; upload a new revision")
                if current.get("state") == "inferring": raise ValueError("Identification is already running; wait for it to finish")
                return {**current, **pending, "inspected_at": now()}
            note_correction()
            record = self.store.transact("submission", identifier, hold)
            self._start_inference(identifier, inspection, requested_by=requested_by,
                                  auto_analyse=analyse_after, analyse_as=analyse_as)
            return record
        note_correction()
        inspection = self.inspect_submission(submission["path"], extra)
        if inspection["workbook_sha256"] != submission["workbook_sha256"]:
            raise ValueError("Workbook hash changed; upload a new revision")
        record = {**submission, **inspection, "inspected_at": now()}
        record.pop("reading_check", None)       # both were about the previous reading
        record.pop("reading_choice", None)
        self._attach_card(record)
        with self.lock:
            if self.store.get("submission", identifier).get("binding_id"):
                raise ValueError("Submission was bound during inference; upload a new revision")
            saved = self.store.put("submission", record, identifier)
        self._record_identification(saved, author=requested_by, budget_usd=budget_usd)
        if self._check_reading(identifier, auto_analyse=analyse_after, analyse_as=analyse_as) is None:
            return saved
        return self.store.get("submission", identifier)

    # -- The reading check ----------------------------------------------------

    # After these an established identity goes on to validation as it always
    # did. A reading that prices differently from the workbook, or not at all,
    # waits for the reviewer instead (the user's rule: no match, no validation).
    READING_PROCEEDS = ("confirmed", "not_checked", "not_checkable", "error")

    def _check_reading(self, identifier, *, auto_analyse=False, analyse_as=None):
        """Rebuild the current reading in Excel and compare it with the workbook.

        Free: Excel time, no agent. The result is kept on the submission (the
        latest) and in the conversation (every one), and nothing about the
        reading changes here - the alternatives it lists wait for a click
        (`adopt_reading`, `retry_reading`). Returns the check, or None when the
        submission moved on while it ran."""
        import reading_check
        submission = self.store.get("submission", identifier)
        stamp = submission.get("inspected_at")
        ok, why = reading_check.applicable(submission)
        def keep(check):
            def mutate(current):
                if current.get("binding_id") or current.get("state") == "inferring" or current.get("inspected_at") != stamp:
                    raise ValueError("The reading changed while it was being checked")
                return {**current, "reading_check": check}
            return self.store.transact("submission", identifier, mutate)
        base = {"version": reading_check.VERSION, "inspected_at": stamp}
        if ok:
            try: keep({**base, "state": "running", "at": now()})
            except (KeyError, ValueError): return None
            try: check = reading_check.run_check(submission, self.artifacts)
            except Exception as exc:
                check = {**base, "at": now(), "state": "error",
                         "reason": f"The check itself failed ({type(exc).__name__}: {exc})"[:500]}
        else:
            check = {**base, "at": now(), "state": "not_checkable", "reason": why}
        try: saved = keep(check)
        except (KeyError, ValueError): return None
        if ok:
            self.store.put("thread_message", {"submission_id": identifier, "kind": "reading_check", "check": check,
                                              "choice": submission.get("reading_choice"), "created_at": now()})
        if auto_analyse and saved.get("state") == "identified" and check["state"] in self.READING_PROCEEDS:
            try: self.analyse(identifier, reviewed_by=analyse_as)
            except ValueError: pass    # someone started one in the meantime
        return check

    def _reading_held(self, identifier):
        submission = self.store.get("submission", identifier)
        if submission.get("binding_id"): raise ValueError("Bound submissions are frozen; upload a new revision")
        if submission.get("state") == "inferring": raise ValueError("Identification is still running; wait for it to finish")
        check = submission.get("reading_check") or {}
        if check.get("state") == "running": raise ValueError("The reading is still being checked; wait for it to finish")
        if any(j.get("submission_id") == identifier and j.get("mode") == "analysis" and j["state"] in ACTIVE_STATES
               for j in self.store.list("job")):
            raise ValueError("A validation of this submission is running; wait for it to finish or cancel it first")
        return submission, check

    def adopt_reading(self, identifier, alternative, *, reviewer, background=False):
        """A named reviewer adopts one of the alternative readings the check
        tried. It is re-applied from the agent's own decision (no agent is
        asked, nothing is spent), checked again, and - if the copy now
        reproduces the workbook - validated under the reviewer's name.
        `background` runs the new check off the caller's thread (the API)."""
        import reading_check
        reviewer = reviewer.strip() if isinstance(reviewer, str) else ""
        if not reviewer: raise ValueError("A named reviewer is required to choose a reading")
        submission, check = self._reading_held(identifier)
        offered = {a["id"]: a for a in check.get("alternatives") or []}
        if alternative not in offered:
            raise ValueError("That reading is not one the last check offered; check the reading again")
        variant = next((v for v in reading_check.variants(submission) if v["id"] == alternative), None)
        if variant is None: raise ValueError("That reading no longer applies to this identification")
        applied = reading_check.apply_variant(submission, variant)
        choice = {"by": reviewer, "at": now(), "id": variant["id"], "label": variant["label"],
                  "detail": variant.get("detail"), "offered": {k: offered[alternative].get(k) for k in
                                                               ("state", "copy_value", "workbook_value", "difference")}}
        stamp = submission.get("inspected_at")
        def mutate(current):
            if current.get("binding_id") or current.get("state") == "inferring" or current.get("inspected_at") != stamp:
                raise ValueError("The submission changed; look at the reading again")
            # Shown as running at once: the check of the adopted reading follows.
            return {**current, **applied, "inspected_at": now(), "reading_choice": choice,
                    "reading_check": {"version": reading_check.VERSION, "state": "running", "at": now()}}
        saved = self.store.transact("submission", identifier, mutate)
        # The choice is the record of the changed reading: the identification
        # above it still shows what the agent read, and this says what changed.
        self._note(identifier, "reading_choice", reviewer,
                   "; ".join(filter(None, (variant["label"], variant.get("detail")))), alternative=variant["id"])
        work = lambda: self._check_reading(identifier, auto_analyse=True, analyse_as=reviewer)
        if not background:
            work()
            return self.store.get("submission", identifier)
        thread = threading.Thread(target=work, daemon=True)
        with self.lock: self.inference_threads["reading:" + identifier] = thread
        thread.start()
        return saved

    def recheck_reading(self, identifier, *, background=False):
        """Check the current reading again: after Excel was unavailable, or the
        server stopped mid-check. Free, so it needs no name; it changes nothing
        but the check, and never starts a validation."""
        import reading_check
        self._reading_held(identifier)
        ok, why = reading_check.applicable(self.store.get("submission", identifier))
        if not ok: raise ValueError(why)
        work = lambda: self._check_reading(identifier)
        if not background:
            work()
            return self.store.get("submission", identifier)
        def running(current):
            return {**current, "reading_check": {**(current.get("reading_check") or {}), "state": "running", "at": now()}}
        saved = self.store.transact("submission", identifier, running)
        thread = threading.Thread(target=work, daemon=True)
        with self.lock: self.inference_threads["reading:" + identifier] = thread
        thread.start()
        return saved

    def wait_for_reading(self, identifier, timeout=600):
        with self.lock: thread = self.inference_threads.get("reading:" + identifier)
        if thread: thread.join(timeout)
        return self.store.get("submission", identifier)

    def retry_reading(self, identifier, *, requested_by):
        """Ask the identification agent again, telling it what the check
        measured. It spends the allowance, so it is named and never automatic."""
        import reading_check
        requested_by = requested_by.strip() if isinstance(requested_by, str) else ""
        if not requested_by: raise ValueError("A named requester is required; asking the agent again spends the Claude allowance")
        submission, check = self._reading_held(identifier)
        if check.get("state") not in ("differs", "incomplete"):
            raise ValueError("Only a reading the check could not confirm is sent back to the agent")
        refused = ((submission.get("inference") or {}).get("decision") or {}).get("rejected_mappings")
        return self.reinspect(identifier, defer_inference=True, guidance=reading_check.feedback(check, refused),
                              requested_by=requested_by, guidance_source=reading_check.FEEDBACK_SOURCE,
                              analyse_after=True)

    def validate_anyway(self, identifier, *, reviewer):
        """Validate a reading the check could not confirm, under a reviewer's
        name. The report carries the check as a failed `reading_rebuild` test."""
        reviewer = reviewer.strip() if isinstance(reviewer, str) else ""
        if not reviewer: raise ValueError("A named reviewer is required to validate an unconfirmed reading")
        submission, check = self._reading_held(identifier)
        if check.get("state") not in ("differs", "incomplete"):
            raise ValueError("The reading is not held; run the validation as usual")
        said = now()
        job = self.analyse(identifier, reviewed_by=reviewer)
        self.store.put("thread_message", {"submission_id": identifier, "kind": "confirmation", "author": reviewer,
                                          "text": "Validate although the framework's copy did not reproduce the workbook",
                                          "job_id": job["id"], "created_at": said})
        return job

    def rebuild_path(self, identifier):
        """The framework's copy from the latest reading check, if one was built."""
        check = self.store.get("submission", identifier).get("reading_check") or {}
        path = Path(check.get("copy_path") or "")
        if not check.get("copy_path") or not path.is_file() or path.resolve().parent != self.artifacts.resolve():
            raise MissingRecord("No copy of this workbook was built")
        return path

    # -- The conversation around one submission ------------------------------

    def threads(self):
        import workflow_threads
        return workflow_threads.threads(self.store)

    def thread(self, identifier):
        import workflow_threads
        return workflow_threads.thread(self.store, identifier)

    # -- System-test evidence -------------------------------------------------

    def _evidence(self, identifier):
        sub = self.store.get("submission", identifier)
        if sub.get("submission_type") != "evidence":
            raise ValueError("This run is not system-test evidence; re-read it as evidence first")
        return sub

    def _note(self, identifier, kind, author, text, **extra):
        return self.store.put("thread_message", {"submission_id": identifier, "kind": kind, "author": author,
                                                 "text": text, "created_at": now(), **extra})

    def convert_to_evidence(self, identifier, *, requested_by):
        """Re-read an uploaded workbook as system-test evidence: Murex did the
        calculating, so there is no model to identify. Nothing is re-uploaded."""
        import evidence_intake
        requested_by = (requested_by or "").strip() if isinstance(requested_by, str) else ""
        if not requested_by: raise ValueError("A named reviewer is required to re-read a run as evidence")
        sub = self.store.get("submission", identifier)
        if sub.get("binding_id"): raise ValueError("Bound submissions are frozen; upload a new revision")
        if sub.get("state") == "inferring": raise ValueError("Identification is still running; wait for it to finish")
        if sub.get("submission_type") == "evidence": raise ValueError("This run is already read as evidence")
        evidence = evidence_intake.parse(sub["path"])
        def mutate(current):
            return {**current, "submission_type": "evidence", "evidence": evidence, "state": "evidence",
                    "identity_basis": "none", "pricing_readiness": "blocked", "pricing_blockers": [],
                    "converted_from_model_at": now()}
        record = self.store.transact("submission", identifier, mutate)
        self._note(identifier, "note", requested_by,
                   f"Re-read as system-test evidence by {requested_by}: {len(evidence['cases'])} test case(s), "
                   f"{evidence['images']} screenshot(s).")
        return record

    def evidence_image(self, identifier, image):
        """One screenshot's bytes. The part comes from the parsed evidence, never the request."""
        import evidence_intake
        sub = self._evidence(identifier)
        found = next((i for c in sub["evidence"]["cases"] for i in c["images"] if i["image"] == image), None)
        if not found: raise MissingRecord(f"Unknown image: {image}")
        return evidence_intake.read_image(sub["path"], found["part"]), found.get("media_type") or "application/octet-stream"

    def read_screenshots(self, identifier, *, requested_by, case_ids=None):
        """Read every (or the named) case's screenshots, as a job. Spends the allowance; named."""
        requested_by = requested_by.strip() if isinstance(requested_by, str) else ""
        if not requested_by: raise ValueError("A named requester is required; reading the screenshots spends the Claude allowance")
        sub = self._evidence(identifier)
        cases = {c["case_id"]: c for c in sub["evidence"]["cases"]}
        wanted = list(case_ids) if case_ids else [cid for cid, c in cases.items() if c["images"]]
        unknown = [cid for cid in wanted if cid not in cases]
        if unknown: raise ValueError(f"Unknown test case(s): {', '.join(unknown)}")
        if not wanted: raise ValueError("No test case has screenshots to read")
        with self.lock:
            if any(j.get("submission_id") == identifier and j.get("mode") in ("evidence_extraction", "evidence_run")
                   and j["state"] in ACTIVE_STATES for j in self.store.list("job")):
                raise ValueError("A step on this run is still in progress")
            # The submitter's prompt, as the reader will be given it; kept on
            # the job so the run shows what steered this reading.
            guidance = workbook_inference.guidance_texts(sub)
            job = self.store.put("job", {"state": "queued", "mode": "evidence_extraction", "submission_id": identifier,
                                        "case_ids": wanted, "requested_by": requested_by, "created_at": now(),
                                        "events": [], "deadline_seconds": min(3600, 300 + 240 * len(wanted)),
                                        **({"guidance": guidance} if guidance else {})})
        return self._launch_job(job)

    def confirm_case(self, identifier, case_id, *, reviewer, corrections=None):
        """A named reviewer confirms what was read for one case - correcting any
        value against the screenshot - and only then is it a Murex reference."""
        import evidence_intake
        reviewer = reviewer.strip() if isinstance(reviewer, str) else ""
        if not reviewer: raise ValueError("A named reviewer is required to confirm Murex's figures")
        sub = self._evidence(identifier)
        case = next((c for c in sub["evidence"]["cases"] if c["case_id"] == case_id), None)
        if not case: raise MissingRecord(f"Unknown test case: {case_id}")
        reading = ((sub.get("readings") or {}).get(case_id) or {}).get("reading")
        if not reading: raise ValueError("Read this case's screenshots first")
        corrections = corrections or {}
        if not isinstance(corrections, dict): raise ValueError("corrections must be an object")
        booked = {k: dict(v) for k, v in reading["booked"].items()}
        figures = [dict(f) for f in reading["figures"]]
        changed = []
        for field, value in (corrections.get("booked") or {}).items():
            if field not in booked and field not in ("quantity", "price", "side", "instrument", "settlement_type"):
                raise ValueError(f"Unknown ticket field: {field}")
            old = (booked.get(field) or {}).get("value")
            booked[field] = {**(booked.get(field) or {}), "value": str(value), "corrected_by": reviewer}
            changed.append(f"{field}: {old!r} -> {value!r}")
        for measure, value in (corrections.get("figures") or {}).items():
            amount = evidence_intake.number(value)
            if amount is None: raise ValueError(f"{measure}: {value!r} is not a number")
            target = next((f for f in figures if f["measure"] == measure and f.get("tab") != "closing"), None)
            if not target: raise ValueError(f"No {measure} was read for this case; it cannot be corrected, only confirmed as read")
            changed.append(f"{measure}: {target['value']!r} -> {amount!r}")
            target.update(value=amount, shown=str(value), corrected_by=reviewer)
        confirmed = {"by": reviewer, "at": now(), "booked": booked, "valuation": reading["valuation"], "figures": figures,
                     "price_basis": reading["price_basis"], "notes": reading.get("notes") or [],
                     "reading_issues": reading.get("issues") or [], "corrections": changed,
                     "reading_id": ((sub.get("readings") or {}).get(case_id) or {}).get("reading_id")}
        confirmed["booking_findings"] = evidence_intake.booking_findings(case, booked)
        self.store.transact("submission", identifier, lambda current: {
            **current, "confirmed_cases": {**(current.get("confirmed_cases") or {}), case_id: confirmed}})
        self._note(identifier, "case_confirmation", reviewer,
                   f"Confirmed {case_id}: {len(figures)} figure(s)" + (f", corrected {len(changed)}" if changed else ""),
                   case_id=case_id, corrections=changed, findings=len(confirmed["booking_findings"]))
        return confirmed

    def market_data_template(self, identifier):
        import market_data
        sub = self._evidence(identifier)
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(sub.get("original_name") or "run").stem).strip("_")[:50] or "run"
        return market_data.template(sub), f"market-data_{stem}_{identifier[:8]}.xlsx"

    def attach_market_data(self, identifier, *, content, uploaded_by):
        """The reviewer's market data for this run. Replaces any earlier upload."""
        import market_data
        uploaded_by = uploaded_by.strip() if isinstance(uploaded_by, str) else ""
        if not uploaded_by: raise ValueError("Put your name to the market data")
        sub = self._evidence(identifier)
        raw = base64.b64decode(content, validate=True)
        if len(raw) > 10 * 1024 * 1024: raise ValueError("The market-data file exceeds 10 MB")
        parsed = market_data.parse(raw)
        known = {c["case_id"] for c in sub["evidence"]["cases"]}
        stray = sorted(set(parsed["cases"]) - known)
        if stray: parsed["issues"].append(f"Rows for unknown test case(s) ignored: {', '.join(stray)}")
        parsed["cases"] = {k: v for k, v in parsed["cases"].items() if k in known}
        # Rows whose `source` cites the live feed carry the snapshot the report
        # cites beside the workbook hash; a tag this run holds no snapshot for
        # is an issue, never silently kept.
        feed_sources, feed_snapshots, feed_issues = _feed_references(raw, sub.get("market_feed_snapshots") or [], known)
        parsed["issues"].extend(feed_issues)
        stored = {**parsed, "uploaded_by": uploaded_by, "uploaded_at": now(), "sha256": hashlib.sha256(raw).hexdigest(),
                  **({"feed_snapshots": feed_snapshots, "feed_sources": feed_sources} if feed_sources else {})}
        self.store.transact("submission", identifier, lambda current: {**current, "market_data": stored})
        blocked = {c["case_id"]: market_data.case_requests(c, stored) for c in sub["evidence"]["cases"]
                   if c["product"] in market_data.PRICED_PRODUCTS}
        missing = {cid: plan["missing"] for cid, plan in blocked.items() if plan["missing"]}
        self._note(identifier, "market_data", uploaded_by,
                   f"Market data for {len(parsed['cases'])} case(s)", issues=parsed["issues"], missing=missing)
        return {"cases": len(parsed["cases"]), "issues": parsed["issues"], "missing": missing}

    def market_data_from_feed(self, identifier, *, requested_by, mapping, valuation_date=None, http=None, providers=None):
        """A live tier-C snapshot (market_feed.py) and this run's market-data
        template pre-filled from it, under the feed's own rules: nothing is
        defaulted, a value for another date or from sources that disagree fills
        nothing and says why, and anything derived says how. The snapshot is
        kept whole on the submission as immutable evidence. Nothing here
        attaches market data: the reviewer checks the filled file and uploads
        it through the normal control, under their name."""
        import market_data
        import market_feed
        from dataclasses import asdict
        from datetime import date as _date
        requested_by = requested_by.strip() if isinstance(requested_by, str) else ""
        if not requested_by: raise ValueError("A named requester is required: the snapshot is recorded under it")
        sub = self._evidence(identifier)
        known = {c["case_id"] for c in sub["evidence"]["cases"]}
        columns = {key for key, _ in market_data.CASE_COLUMNS}
        if not isinstance(mapping, dict) or not mapping:
            raise ValueError('Say which case takes which series, as {"<case_id>": {"spot": "NPN.JO", '
                             '"discount_factor": ["ZAR", "rate_3m"]}}')
        clean, fx, equities, currencies = {}, set(), set(), set()
        for case_id, fields in mapping.items():
            if case_id not in known: raise ValueError(f"Unknown test case: {case_id}")
            if not isinstance(fields, dict) or not fields:
                raise ValueError(f"{case_id}: expected an object naming a series per template column")
            clean[case_id] = {}
            for field, subject in fields.items():
                if field not in columns:
                    raise ValueError(f"{case_id}: {field} is not a column of the market-data template")
                if isinstance(subject, (list, tuple)):
                    if len(subject) != 2 or not all(isinstance(x, str) and x.strip() for x in subject):
                        raise ValueError(f'{case_id}: {field} takes [currency, rate field], such as ["ZAR", "rate_3m"]')
                    currencies.add(subject[0]); clean[case_id][field] = tuple(subject)
                elif isinstance(subject, str) and subject.strip():
                    (fx if "/" in subject else equities).add(subject.strip())
                    clean[case_id][field] = subject.strip()
                else:
                    raise ValueError(f"{case_id}: {field} needs a series, such as NPN.JO or USD/ZAR")
        if valuation_date is None:
            dates = sorted({((c.get("valuation") or {}).get("system_date") or {}).get("date")
                            for c in (sub.get("confirmed_cases") or {}).values()} - {None})
            if len(dates) > 1:
                raise ValueError("The confirmed cases carry different valuation dates ("
                                 + ", ".join(dates) + "); say which one the snapshot is for")
            if not dates:
                raise ValueError("No confirmed case states the valuation date; pass valuation_date")
            valuation_date = dates[0]
        try:
            valuation_date = _date.fromisoformat(str(valuation_date)).isoformat()
        except ValueError:
            raise ValueError(f"valuation_date must be a YYYY-MM-DD date, not {valuation_date!r}") from None
        http = http or market_feed.Http()
        snap = market_feed.take_snapshot(valuation_date, fx=sorted(fx), equities=sorted(equities),
                                         rates=sorted(currencies), http=http, providers=providers)
        # Serialised before the fill: reconcile annotates the observations it
        # chooses, and the stored snapshot must stay exactly what came back.
        observations = [asdict(o) for o in snap.observations]
        record = {"kind": "market_feed_snapshot", "version": snap.version, "sha256": snap.sha256(),
                  "taken_at": snap.taken_at, "valuation_date": snap.valuation_date, "json": snap.to_json(),
                  "raw": list(http.raw_log), "requested_by": requested_by,
                  "mapping": {cid: {f: (list(v) if isinstance(v, tuple) else v) for f, v in fields.items()}
                              for cid, fields in clean.items()},
                  "counts": {"observations": len(observations),
                             "values": sum(1 for o in observations if o["value"] is not None),
                             "errors": sum(1 for o in observations if o["error"])}}
        self.store.transact("submission", identifier, lambda current: {
            **current, "market_feed_snapshots": [*(current.get("market_feed_snapshots") or []), record]})
        filled, log = market_feed.fill_template(market_data.template(sub), snap, clean)
        filled_count = sum(1 for _, notes in log for note in notes if ": feed:" in note)
        refused = sum(1 for _, notes in log for note in notes if "not filled" in note)
        self._note(identifier, "market_feed", requested_by,
                   f"Feed snapshot {record['sha256'][:12]}: {filled_count} value(s) filled, {refused} refused",
                   sha256=record["sha256"], filled=filled_count, refused=refused, notes=list(snap.notes))
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(sub.get("original_name") or "run").stem).strip("_")[:50] or "run"
        return {"snapshot_sha256": record["sha256"], "valuation_date": valuation_date,
                "filled_template": base64.b64encode(filled).decode(),
                "filename": f"market-data_{stem}_{identifier[:8]}_feed-{record['sha256'][:8]}.xlsx",
                "log": log, "observations": observations, "notes": list(snap.notes),
                "filled": filled_count, "refused": refused}

    def market_feed_snapshots(self, identifier):
        """Every snapshot taken for this run, newest last, without the raw bodies."""
        sub = self._evidence(identifier)
        return [{k: s.get(k) for k in ("sha256", "taken_at", "valuation_date", "requested_by", "counts")}
                for s in sub.get("market_feed_snapshots") or []]

    def market_feed_snapshot(self, identifier, sha256):
        sub = self._evidence(identifier)
        for s in sub.get("market_feed_snapshots") or []:
            if s.get("sha256") == sha256: return s
        raise MissingRecord(f"Unknown market-feed snapshot: {sha256}")

    def propose_forward_recipes(self, identifier, *, requested_by):
        """Dry-run the shipped QuantLib forward recipes on this run's market data
        and record them as candidates. A named reviewer approves them in Pricers;
        nothing here approves anything."""
        import market_data
        requested_by = requested_by.strip() if isinstance(requested_by, str) else ""
        if not requested_by: raise ValueError("A named requester is required")
        sub = self._evidence(identifier)
        if not sub.get("market_data"): raise ValueError("Upload the market data first: the proposals are dry-run on it")
        proposals = {}
        for case in sub["evidence"]["cases"]:
            if case["product"] not in market_data.PRICED_PRODUCTS: continue
            plan = market_data.case_requests(case, sub["market_data"])
            for request in plan["requests"]:
                proposals.setdefault(request["adapter"], (case["case_id"], request["inputs"]))
        if not proposals:
            raise ValueError("No forward case has complete market data yet; the proposals are dry-run on a complete one")
        records = []
        for adapter, (case_id, inputs) in sorted(proposals.items()):
            recipe = json.loads((ROOT / "quant_model_sources" / "recipe_proposals" /
                                 ("equity_forward_yield.json" if adapter == market_data.YIELD_RECIPE
                                  else "equity_forward_cash_dividends.json")).read_text(encoding="utf-8"))
            recipes.validate_recipe(recipe, reserved=HAND_WRITTEN)
            gaps = recipes.validate_recipe_inputs(recipe, inputs)
            if gaps:
                dry = {"inputs_sha256": digest(inputs), "error": "; ".join(gaps), "fault": "inputs"}
            else:
                slot = price_many([{"recipe": recipe, "adapter": adapter, "inputs": inputs}])[0]
                dry = ({"inputs_sha256": digest(inputs), "error": slot["error"], "fault": "recipe"} if "error" in slot else
                       {"inputs_sha256": digest(inputs), "value": slot["value"], "engine": slot.get("engine"),
                        "quotation_basis": slot.get("quotation_basis"), "cross_check": slot.get("cross_check"),
                        "volatility_independence": slot.get("volatility_independence"), "error": None, "fault": None})
            record = recipes.candidate_record(recipe, submission_id=identifier, model_name="Equity forward",
                                              proposed_by={"source": "shipped proposal", "case": case_id},
                                              requested_by=requested_by, dry_run=dry)
            try:
                existing = self.store.get("recipe_candidate", record["id"])
                if existing.get("state") in ("approved", "rejected"):
                    records.append(existing); continue
            except MissingRecord:
                pass
            records.append(self.store.put("recipe_candidate", record, record["id"]))
        self._note(identifier, "recipe_proposal", requested_by,
                   "Proposed the QuantLib forward recipe(s) " + ", ".join(r["adapter"] for r in records)
                   + " for review under Pricers", candidates=[{"id": r["id"], "adapter": r["adapter"], "state": r["state"],
                                                              "dry_run": r.get("dry_run")} for r in records])
        return records

    def run_evidence(self, identifier, *, reviewed_by):
        reviewed_by = reviewed_by.strip() if isinstance(reviewed_by, str) else ""
        if not reviewed_by: raise ValueError("A named reviewer is required to run the comparison")
        sub = self._evidence(identifier)
        if not sub.get("confirmed_cases"): raise ValueError("Confirm at least one test case's Murex figures first")
        with self.lock:
            if any(j.get("submission_id") == identifier and j.get("mode") in ("evidence_extraction", "evidence_run")
                   and j["state"] in ACTIVE_STATES for j in self.store.list("job")):
                raise ValueError("A step on this run is still in progress")
            job = self.store.put("job", {"state": "queued", "mode": "evidence_run", "submission_id": identifier,
                                        "reviewed_by": reviewed_by, "artifact_dir": str(self.artifacts.resolve()),
                                        "created_at": now(), "events": [], "deadline_seconds": 900})
        return self._launch_job(job)

    def run_log(self, identifier, fmt="md"):
        """The full record of one run as (text, file name, media type)."""
        import run_logs
        if fmt not in ("md", "json"): raise ValueError("A run log is md or json")
        log = run_logs.collect(self.store, identifier, artifacts=self.artifacts)
        text = run_logs.to_json(log) if fmt == "json" else run_logs.markdown(log)
        mime = "application/json; charset=utf-8" if fmt == "json" else "text/markdown; charset=utf-8"
        return text, run_logs.filename(log, fmt), mime

    def confirm(self, identifier, *, reviewer):
        """A named reviewer accepts the presumed identity and validation runs
        under their name. The confirmation is recorded in the conversation."""
        reviewer = reviewer.strip() if isinstance(reviewer, str) else ""
        if not reviewer: raise ValueError("A named reviewer is required to confirm an identity")
        submission = self.store.get("submission", identifier)
        if submission.get("identity_basis") not in ("established", "presumed"):
            raise ValueError("Only an identified or presumed model can be confirmed; correct the identification first")
        said = now()        # the confirmation reads before the run it started
        job = self.analyse(identifier, reviewed_by=reviewer)
        self.store.put("thread_message", {"submission_id": identifier, "kind": "confirmation", "author": reviewer,
                                          "text": f"Confirmed {submission.get('inferred_model_name') or 'the identity'}",
                                          "job_id": job["id"], "created_at": said})
        return job

    def ask(self, identifier, *, author, text):
        """A reviewer's question about this run, answered in the background by
        an agent that reads only what the framework recorded and never acts."""
        if not isinstance(author or "", str) or not isinstance(text or "", str):
            raise ValueError("The question and the name must be text")
        author, text = (author or "").strip(), (text or "").strip()
        if not author: raise ValueError("Put your name to the question; the answer spends the Claude allowance")
        if not text: raise ValueError("Ask something")
        if len(text) > 2000: raise ValueError("A question must be at most 2000 characters")
        self.store.get("submission", identifier)
        with self.lock:
            waiting = next((m for m in self.store.list("thread_message") if m.get("submission_id") == identifier
                            and m.get("kind") == "question" and m.get("state") == "pending"), None)
            if waiting: raise ValueError("The previous question is still being answered")
            message = self.store.put("thread_message", {"submission_id": identifier, "kind": "question", "author": author,
                                                        "text": text, "state": "pending", "created_at": now()})
        def work():
            try:
                answer = {**self.answer_question(identifier, message["id"]), "at": now()}
                state = "answered"
            except Exception as exc:
                answer, state = {"error": f"{type(exc).__name__}: {exc}"[:400], "at": now()}, "failed"
            try: self.store.transact("thread_message", message["id"], lambda m: {**m, "state": state, "answer": answer})
            except (KeyError, ValueError): pass
        thread = threading.Thread(target=work, daemon=True)
        with self.lock: self.inference_threads["ask:" + message["id"]] = thread
        thread.start()
        return message

    def answer_question(self, identifier, message_id):
        import thread_assistant
        return thread_assistant.answer(self.store, identifier, message_id)

    def wait_for_answer(self, message_id, timeout=330):
        with self.lock: thread = self.inference_threads.get("ask:" + message_id)
        if thread: thread.join(timeout)
        return self.store.get("thread_message", message_id)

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
        # A theoretical match must be specific, never a broad 'Black' substring:
        # the card must carry the adapter's registered name, or a reviewer
        # must have explicitly linked it to this adapter.
        if not cards.card_serves_adapter(card, adapter):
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
        error = (submission.get('inference') or {}).get('error')
        if error:
            # Nothing was read, so there is nothing to validate or document.
            from assessment import withhold_reasons
            reason = withhold_reasons(submission, {})[0]
            raise ValueError(f"{reason['text']}. {reason['action']}.")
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

    def set_live_market(self, identifier, series, *, reviewer, run=True):
        """Name, under a reviewer's name, the live series that stand for the
        trade's market inputs (live_market.py): from then on every validation
        of this submission is also tested on the live market. `series` None
        stops it. Saving starts a validation, which spends on the
        documentation, so it is the reviewer's click, never the framework's."""
        import live_market
        reviewer = " ".join(str(reviewer or "").split())
        if not reviewer:
            raise ValueError("Put your name to it: every validation of this run is tested on these series under it")
        submission, _ = self._reading_held(identifier)
        if submission.get("submission_type") == "evidence":
            raise ValueError("An evidence run has no model to test on the live market")
        if series is None:
            if not submission.get("live_market"): raise ValueError("This run is not being tested on the live market")
            self.store.transact("submission", identifier, lambda latest: {k: v for k, v in latest.items() if k != "live_market"})
            note = self._note(identifier, "live_market", reviewer, "Stop testing on the live market", cleared=True)
            return {"cleared": True, "message_id": note["id"]}
        clean = live_market.validate_series(submission, series)
        choice = {"version": live_market.VERSION, "series": clean, "by": reviewer, "at": now(),
                  "adapter": (submission.get("specification") or {}).get("adapter"),
                  "inspected_at": submission.get("inspected_at")}
        self.store.transact("submission", identifier, lambda latest: {**latest, "live_market": choice})
        self._note(identifier, "live_market", reviewer, "Test every validation on the live market: " + live_market.describe(clean),
                   series=clean)
        if not run: return {"live_market": choice}
        # The identity a reviewer took responsibility for stays theirs.
        last = next((j for j in self.store.list("job") if j.get("submission_id") == identifier and j.get("mode") == "analysis"), None)
        return self.analyse(identifier, reviewed_by=(last or {}).get("reviewed_by"))

    def redocument(self, report_id, *, requested_by):
        """"Write documentation again": only the write-up of a held report, on
        its finished validation. Asked for by a named person, because it spends
        their Claude allowance; never started by the framework itself."""
        from assessment import of_report
        name = " ".join(str(requested_by or "").split())
        if not name: raise ValueError("Put your name to it: writing the documentation spends your Claude allowance")
        report = self.store.get('report', report_id)
        verdict = of_report(report)
        if not verdict or verdict['state'] != 'held':
            raise ValueError("Only a report held for its documentation can have it written again"
                             + (f"; this one is {verdict['state']}" if verdict else ""))
        if any(r.get('supersedes') == report_id for r in self.store.list('report')):
            raise ValueError("This report's documentation has already been written again; open the newer report")
        with self.lock:
            running = next((j for j in self.store.list('job') if j.get('mode') == 'documentation'
                            and j.get('source_report_id') == report_id and j['state'] in ACTIVE_STATES), None)
            if running: raise ValueError(f"The documentation is already being written (job {running['id']})")
            job = self.store.put('job', {'state':'queued','mode':'documentation','source_report_id':report_id,
                                        'submission_id':(report.get('submission') or {}).get('id'),
                                        'requested_by':name,'artifact_dir':str(self.artifacts.resolve()),
                                        'created_at':now(),'events':[],'deadline_seconds':900})
        return self._launch_job(job)

    def search_pricer(self, submission_id, *, requested_by, feedback=None):
        """Ask the pricer-search agent for a recipe, as a job. Only for a
        submission the identification named as a model no adapter implements,
        and only when someone puts their name to spending the allowance."""
        if not (requested_by or '').strip():
            raise ValueError('A named requester is required; the search spends the Claude allowance')
        submission = self.store.get('submission', submission_id)
        if submission.get('state') == 'inferring':
            raise ValueError('Model inference is still running; retry when the submission settles')
        decision = (submission.get('inference') or {}).get('decision') or {}
        if submission.get('identity_basis') != 'none' or decision.get('status') != 'unsupported':
            raise ValueError('A pricer search is only for a submission identified as a model no registered adapter implements')
        if feedback is not None and (not isinstance(feedback, str) or len(feedback) > 2000):
            raise ValueError('Feedback must be one string of at most 2000 characters')
        with self.lock:
            running = next((j for j in self.store.list('job')
                            if j.get('mode') == 'pricer_search' and j.get('submission_id') == submission_id
                            and j['state'] in ACTIVE_STATES), None)
            if running:
                raise ValueError(f"A pricer search for this submission is already {running['state']} (job {running['id']})")
            job = self.store.put('job', {'state': 'queued', 'mode': 'pricer_search', 'submission_id': submission_id,
                                        'requested_by': requested_by.strip(), 'feedback': feedback or None,
                                        'created_at': now(), 'events': [], 'deadline_seconds': 600})
        return self._launch_job(job)

    def approve_recipe(self, candidate_id, *, reviewer):
        """Write a candidate with a successful dry run to the recipes directory.

        The registry reads that directory once per process, so the response
        says a restart is required; the server's stale guard enforces it.
        """
        if not (reviewer or '').strip(): raise ValueError('A named reviewer is required to approve a recipe')
        record = self.store.get('recipe_candidate', candidate_id)
        if record.get('state') == 'approved': raise ValueError('Candidate is already approved')
        if record.get('state') != 'candidate':
            raise ValueError(f"Only a candidate with a successful dry run can be approved; this one is {record.get('state')}")
        dry_run = record.get('dry_run') or {}
        if dry_run.get('error') or 'value' not in dry_run: raise ValueError('The candidate has no successful dry run')
        if record.get('catalogue_key') != recipes.catalogue_key():
            raise ValueError('The candidate was proposed against a different QuantLib catalogue; search again')
        adapter = record['adapter']
        if adapter in HAND_WRITTEN: raise ValueError(f"{adapter!r} is a hand-written adapter")
        existing = recipes.approved_recipe_path(adapter)
        if existing.exists():
            current = json.loads(existing.read_text(encoding='utf-8'))
            if current.get('recipe_sha256') != record['recipe_sha256']:
                raise ValueError(f"An approved recipe named {adapter!r} with different content already exists; reject it first or choose another name")
        def mutate(current):
            if current.get('state') != 'candidate': raise ValueError(f"Candidate is already {current.get('state')}")
            return {**current, 'state': 'approved',
                    'review': {**(current.get('review') or {}), 'approved_by': reviewer.strip(), 'approved_at': now()}}
        approved = self.store.transact('recipe_candidate', candidate_id, mutate)
        path = recipes.write_approved_recipe(approved)
        mg.append_research_log({'action': 'approve-recipe', 'adapter': adapter, 'recipe_sha256': approved['recipe_sha256'],
                                'approved_by': reviewer.strip(), 'path': str(path), 'submission_id': approved.get('submission_id')})
        return {**approved, 'path': str(path), 'restart_required': True}

    def reject_recipe(self, candidate_id, *, reviewer, reason=''):
        if not (reviewer or '').strip(): raise ValueError('A named reviewer is required to reject a recipe')
        if not isinstance(reason, str) or len(reason) > 2000: raise ValueError('The reason must be one string of at most 2000 characters')
        def mutate(current):
            if current.get('state') == 'approved': raise ValueError('An approved recipe is removed by deleting its file, not by rejecting the candidate')
            return {**current, 'state': 'rejected',
                    'review': {**(current.get('review') or {}), 'rejected_by': reviewer.strip(), 'reason': reason, 'rejected_at': now()}}
        return self.store.transact('recipe_candidate', candidate_id, mutate)

    def propose_lessons(self, agent, *, requested_by, automatic=False):
        """Ask the lessons agent to draft lessons from one agent's recorded runs, as a job."""
        import agent_lessons
        agent_lessons._agent(agent)
        requested_by = agent_lessons._person(requested_by, 'requester (the proposal spends the Claude allowance)')
        with self.lock:
            running = next((j for j in self.store.list('job')
                            if j.get('mode') == 'lesson_proposal' and j.get('agent') == agent
                            and j['state'] in ACTIVE_STATES), None)
            if running:
                raise ValueError(f"Lessons for the {agent} agent are already being proposed (job {running['id']})")
            job = self.store.put('job', {'state': 'queued', 'mode': 'lesson_proposal', 'agent': agent,
                                        'requested_by': requested_by, 'automatic': bool(automatic),
                                        'created_at': now(), 'events': [], 'deadline_seconds': 420})
        return self._launch_job(job)

    def auto_draft_lessons(self):
        """One tick of automatic drafting: start a proposal for every agent that
        is due. Returns what it decided per agent, for the log."""
        import agent_lessons
        decisions = {}
        for agent in agent_lessons.AGENTS:
            status = agent_lessons.auto_status(agent, self.store)
            if status['due']:
                try:
                    job = self.propose_lessons(agent, requested_by=agent_lessons.AUTO_REQUESTER, automatic=True)
                    decisions[agent] = f"drafting (job {job['id']})"
                except ValueError as exc:  # a proposal started between the check and the launch
                    decisions[agent] = str(exc)
            else:
                decisions[agent] = status['reason']
        return decisions

    def draft_lesson(self, agent, *, author, title, text, evidence, category='agent_contract', note=''):
        import agent_lessons
        with self.lock:
            return agent_lessons.draft(self.store, agent, author=author, title=title, text=text,
                                       evidence=evidence, category=category, note=note)

    def approve_lesson(self, proposal_id, *, reviewer, title=None, text=None):
        import agent_lessons
        with self.lock:
            return agent_lessons.approve(self.store, proposal_id, reviewer=reviewer, title=title, text=text)

    def reject_lesson(self, proposal_id, *, reviewer, reason=''):
        import agent_lessons
        with self.lock:
            return agent_lessons.reject(self.store, proposal_id, reviewer=reviewer, reason=reason)

    def retire_lesson(self, agent, lesson_id, *, reviewer, reason=''):
        import agent_lessons
        with self.lock:
            return agent_lessons.retire(agent, lesson_id, reviewer=reviewer, reason=reason)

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

    def pdf_path(self, report_id):
        """Where a report's PDF lives. Analysis jobs record their own target;
        every other report is exported beside them, under the same name."""
        job = next((j for j in self.store.list("job") if j.get("report_id") == report_id and j.get("pdf_path")), None)
        return Path(job["pdf_path"]) if job else self.artifacts / f"{report_id}.pdf"

    def audit_path(self, report_id):
        """Where a report's audit workbook lives: beside its PDF, under the same name."""
        job = next((j for j in self.store.list("job") if j.get("report_id") == report_id and j.get("audit_path")), None)
        return Path(job["audit_path"]) if job else self.pdf_path(report_id).with_suffix(".xlsx")

    def issued(self, report):
        """Refuse a deliverable of a report its assessment does not issue."""
        from assessment import of_report, refusal
        verdict = of_report(report)
        if verdict and verdict["state"] != "issued": raise ValueError(refusal(verdict))
        return report

    def audit_workbook(self, report_id):
        """The audit workbook for a model-validation report, written (and calculated) if missing or stale."""
        from audit_workbook import is_current, write_audit_workbook
        report = self.store.get("report", report_id)
        if report.get("template") != "model_validation":
            raise MissingRecord("Only a model-validation report has an audit workbook")
        self.issued(report)
        target = self.audit_path(report_id)
        if not is_current(target):
            built = write_audit_workbook(report, target)
            job = next((j for j in self.store.list("job") if j.get("report_id") == report_id), None)
            if job:
                # Where the artifact is and what Excel made of it - never the
                # job's state, which update_job keeps final once it is reached.
                fields = {"audit_path": str(target), "audit_error": None, "audit_check": built["check"]}
                try: self.store.transact("job", job["id"], lambda record: {**record, **fields})
                except (KeyError, ValueError): pass
        return report, target

    def documents(self):
        """One summary row per finished report, newest first.

        The report records carry whole card and submission snapshots, which is
        far more than a list needs. This is what the Documentation tab reads:
        what the document is about, how it came out, and where its PDF is.
        """
        from assessment import of_report
        jobs = {j["report_id"]: j for j in self.store.list("job") if j.get("report_id")}
        reports = self.store.list("report")
        # A held report whose documentation was written again is history: the
        # newer report stands for the run.
        superseded = {r["supersedes"] for r in reports if r.get("supersedes")}
        rows = []
        for report in reports:
            if report["id"] in superseded: continue
            job = jobs.get(report["id"], {})
            submission = report.get("submission") or {}
            run = report.get("run") or {}
            path = Path(job["pdf_path"]) if job.get("pdf_path") else self.artifacts / f"{report['id']}.pdf"
            exists = path.exists()
            if report.get("template") == "system_test_evidence":
                summary = (report.get("results") or {}).get("summary") or {}
                row = {"kind": "evidence", "title": f"System test evidence: {submission.get('original_name') or 'workbook'}",
                       "model": f"{summary.get('priced', 0)} priced with QuantLib, {summary.get('no_adapter', 0)} without an adapter",
                       "state": "completed" if summary.get("comparisons") else "partial",
                       "counts": summary.get("statuses") or {}, "completeness": None, "gaps": 0, "card": None}
            elif report.get("template") == "model_validation":
                doc = report.get("documentation") or {}
                validation = run.get("validation") or {}
                known = doc.get("knowledge_card") or {}
                row = {"kind": "documentation", "title": doc.get("title") or "Model documentation",
                       "model": doc.get("scope"), "state": validation.get("state"),
                       "counts": validation.get("counts") or {},
                       "completeness": (doc.get("completeness") or {}).get("technical"),
                       "gaps": len((doc.get("completeness") or {}).get("gaps") or []),
                       "card": {"label": known.get("label"), "basis": (known.get("link") or {}).get("basis")}
                               if known.get("label") else None}
            else:
                card = report.get("card_snapshot") or {}
                summary = run.get("case_summary") or {}
                row = {"kind": "valuation", "title": card.get("label") or "Base valuation report",
                       "model": ADAPTERS.get(run.get("adapter"), {}).get("label", run.get("adapter")),
                       "state": run.get("state"),
                       "counts": {k: v for k, v in summary.items() if k != "total" and v} or {},
                       "completeness": None, "gaps": 0,
                       "card": {"label": card.get("label"), "basis": None} if card.get("label") else None}
            verdict = of_report(report)
            if verdict:
                row["assessment"] = {"state": verdict["state"], "summary": verdict.get("summary"),
                                     "reasons": verdict.get("reasons") or [], "legacy": bool(verdict.get("legacy")),
                                     "gaps": len([g for g in verdict.get("gaps") or [] if g["area"] != "Governance"]),
                                     "findings": len(verdict.get("findings") or [])}
            if report.get("template") == "model_validation" and (not verdict or verdict["state"] == "issued"):
                audit = Path(job["audit_path"]) if job.get("audit_path") else path.with_suffix(".xlsx")
                row["audit"] = {"path": str(audit.resolve()), "exists": audit.exists(), "error": job.get("audit_error"),
                                "check": job.get("audit_check")}
            if verdict and verdict["state"] != "issued":
                # A file that exists gets sent on: an unissued report offers none.
                exists = False
            rows.append({**row, "id": report["id"], "template": report.get("template"),
                         "created_at": report.get("created_at"), "review_status": report.get("review_status"),
                         "workbook": submission.get("original_name"), "submission_id": submission.get("id"),
                         "identity_basis": submission.get("identity_basis"),
                         "pdf": {"path": str(path.resolve()), "exists": exists,
                                 "bytes": path.stat().st_size if exists else None,
                                 "error": job.get("pdf_error")}})
        return rows

    def reveal(self, report_id):
        """Open the folder holding a report's PDF, with the file selected.

        The path comes from the store, never from the request: the report id
        only selects a record, so a caller cannot point this at another file.
        A PDF that was never exported, or was exported before the rendering
        code last changed, is exported first, so the folder shows what a
        re-render would.
        """
        report = self.issued(self.store.get("report", report_id))
        target = self.pdf_path(report["id"]).resolve()
        from report_templates import pdf_is_current
        if not pdf_is_current(target):
            from report_templates import export_pdf
            export_pdf(report, target)
        if os.name == "nt":
            subprocess.Popen(["explorer", f"/select,{target}"])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target.parent)])
        return {"path": str(target), "folder": str(target.parent)}

    def recover_interrupted(self):
        from workbook_execution import sweep_excel_leftovers
        for job in self.store.list("job"):
            if job["state"] in ACTIVE_STATES and job["id"] not in self.processes:
                self._kill_recorded_worker(job)
                try:
                    update_job(self.store, job["id"], {"state": "interrupted", "error": "Server restarted; rerun explicitly."})
                except (KeyError, ValueError): pass
        for sub in self.store.list("submission"):
            if (sub.get("reading_check") or {}).get("state") == "running":
                def stopped(current):
                    if (current.get("reading_check") or {}).get("state") != "running": return current
                    return {**current, "reading_check": {**current["reading_check"], "state": "not_checked", "at": now(),
                                                         "reason": "The server stopped while the reading was being checked"}}
                try: self.store.transact("submission", sub["id"], stopped)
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
    mode = store.get('job', identifier).get('mode')
    if mode == 'analysis':
        return execute_analysis_job(store, identifier)
    if mode == 'documentation':
        return execute_documentation_job(store, identifier)
    if mode == 'pricer_search':
        return execute_pricer_search_job(store, identifier)
    if mode == 'lesson_proposal':
        return execute_lesson_job(store, identifier)
    if mode == 'evidence_extraction':
        return execute_evidence_extraction_job(store, identifier)
    if mode == 'evidence_run':
        return execute_evidence_run_job(store, identifier)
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


def execute_pricer_search_job(store, identifier):
    """Load the catalogue, ask the agent, dry-run, record the candidate.

    A catalogue that cannot be built is the environment's fault and is marked
    so; the agent's verdicts are all records the reviewer reads, and only the
    agent being unreachable fails the job.
    """
    import pricer_search
    from quantlib_catalogue import CatalogueUnavailable, load as load_catalogue
    def event(message):
        update_job(store, identifier, lambda record: {'state': 'running',
            'events': [*record.get('events', []), {'at': now(), 'message': message}]})
    try:
        job = store.get('job', identifier)
        submission = store.get('submission', job['submission_id'])
        event('Loading the QuantLib catalogue for this interpreter version')
        catalogue = load_catalogue()
        event('Asking the pricer-search agent for a declarative recipe')
        record = pricer_search.search(submission, store, requested_by=job['requested_by'],
                                      feedback=job.get('feedback'), catalogue=catalogue)
        event(f"Recorded candidate {record['id'][:12]} in state {record['state']}")
        update_job(store, identifier, {'state': 'completed', 'candidate_id': record['id'], 'candidate_state': record['state']})
        store.transact('submission', submission['id'], lambda latest: {**latest, 'latest_candidate_id': record['id']})
    except Exception as exc:
        try:
            update_job(store, identifier, {'state': 'failed', 'error': str(exc) or type(exc).__name__,
                                           'fault': 'environment' if isinstance(exc, CatalogueUnavailable) else None})
        except (KeyError, ValueError):
            pass  # already terminal; never displace a cancellation or timeout verdict


def execute_lesson_job(store, identifier):
    """Read one agent's recorded runs and store the lessons proposed from them."""
    import agent_lessons
    def event(message):
        update_job(store, identifier, lambda record: {'state': 'running',
            'events': [*record.get('events', []), {'at': now(), 'message': message}]})
    try:
        job = store.get('job', identifier)
        event(f"Reading the recorded runs of the {job['agent']} agent and asking for lessons")
        result = agent_lessons.propose(job['agent'], store, requested_by=job['requested_by'])
        event(f"{len(result['proposals'])} lesson(s) proposed for review; {len(result['dropped'])} dropped")
        update_job(store, identifier, {'state': 'completed', 'proposal_ids': result['proposals'],
                                       'dropped': result['dropped'], 'summary': result['summary'],
                                       'cost_usd': result.get('cost_usd')})
    except Exception as exc:
        try:
            update_job(store, identifier, {'state': 'failed', 'error': str(exc) or type(exc).__name__})
        except (KeyError, ValueError):
            pass  # already terminal; never displace a cancellation or timeout verdict


def execute_evidence_extraction_job(store, identifier):
    """Read each named case's screenshots; one case's failure is that case's."""
    import evidence_agent
    import evidence_intake
    def event(message):
        update_job(store, identifier, lambda record: {'state': 'running',
            'events': [*record.get('events', []), {'at': now(), 'message': message}]})
    try:
        job = store.get('job', identifier)
        submission = store.get('submission', job['submission_id'])
        cases = {c['case_id']: c for c in submission['evidence']['cases']}
        done, failed, spent = 0, 0, 0.0
        for case_id in job['case_ids']:
            if store.get('job', identifier)['state'] not in ACTIVE_STATES: return
            case = cases[case_id]
            event(f"Reading {case_id}: {len(case['images'])} screenshot(s)")
            images = [{**i, 'data': evidence_intake.read_image(submission['path'], i['part'])}
                      for i in case['images'] if i.get('media_type')]
            try:
                record = evidence_agent.read_case(case, images, store, requested_by=job['requested_by'],
                                                  guidance=job.get('guidance'))
                entry = {'reading': record['reading'], 'reading_id': record['id'], 'cached': record.get('cached'),
                         'cost_usd': None if record.get('cached') else record.get('cost_usd'), 'at': now(), 'error': None}
                done += 1
                spent += entry['cost_usd'] or 0.0
            except Exception as exc:
                entry = {'reading': None, 'error': f"{type(exc).__name__}: {exc}"[:500], 'at': now()}
                failed += 1
            store.transact('submission', submission['id'], lambda current, case_id=case_id, entry=entry: {
                **current, 'readings': {**(current.get('readings') or {}), case_id: entry}})
        update_job(store, identifier, {'state': 'completed', 'read': done, 'failed': failed, 'cost_usd': round(spent, 4)})
    except Exception as exc:
        try: update_job(store, identifier, {'state': 'failed', 'error': str(exc) or type(exc).__name__})
        except (KeyError, ValueError): pass


def execute_evidence_run_job(store, identifier):
    """Price what QuantLib can, recalculate the tester's checks, compare with Murex, report."""
    import evidence_run
    from report_templates import export_pdf
    from workbook_execution import recalculate_cells
    def event(message):
        update_job(store, identifier, lambda record: {'state': 'running',
            'events': [*record.get('events', []), {'at': now(), 'message': message}]})
    try:
        job = store.get('job', identifier)
        submission = store.get('submission', job['submission_id'])
        requests, plans = evidence_run.plan_pricing(submission, set(ADAPTERS))
        priced = []
        if requests:
            event(f"Pricing {len(requests)} QuantLib request(s)")
            priced = price_many(requests, timeout=240)
        checks = {c['cell']: {'sheet': c['sheet'], 'cell': c['coordinate']}
                  for case in submission['evidence']['cases'] if case['case_id'] in (submission.get('confirmed_cases') or {})
                  for c in case.get('tester_checks') or []}
        tester_values, tester_error = {}, None
        if checks:
            event(f"Recalculating {len(checks)} tester check(s) in Excel, macros disabled")
            try: tester_values = recalculate_cells(submission['path'], checks)
            except Exception as exc: tester_error = f"{type(exc).__name__}: {exc}"[:400]
        event('Comparing with Murex and writing the report')
        results = evidence_run.assemble(submission, priced, plans, tester_values, tester_error, compare)
        report = store.put('report', evidence_run.report_record(submission, results, run_by=job.get('reviewed_by')))
        event('Rendering and exporting the PDF')
        target = Path(job['artifact_dir']) / (report['id'] + '.pdf')
        pdf_error = None
        try: export_pdf(report, target)
        except Exception as exc: pdf_error = f"{type(exc).__name__}: {exc}"[:500]
        update_job(store, identifier, {'state': 'completed', 'report_id': report['id'],
                                       'pdf_path': None if pdf_error else str(target), 'pdf_error': pdf_error,
                                       'summary': results['summary']})
        store.transact('submission', submission['id'], lambda latest: {**latest, 'latest_report_id': report['id']})
    except Exception as exc:
        try: update_job(store, identifier, {'state': 'failed', 'error': str(exc) or type(exc).__name__})
        except (KeyError, ValueError): pass


def binding_for(submission):
    """How a submission's reading maps onto its workbook's cells: the inputs
    that may be written, the structured ranges, and the outputs read back."""
    spec = submission['specification']
    scalar_cells = {k: {'sheet': v['sheet'], 'cell': v['cell'], 'scale': v.get('scale', 1)}
                    for k, v in submission.get('suggested_inputs', {}).items()
                    if k in spec['inputs'] and v.get('sheet') and not v.get('derived')}
    # `read_only` marks cells that are read and never written: computed by
    # the workbook's own formulas, or translated on the way in.
    structured = [{k: v[k] for k in ('path', 'sheet', 'range', 'read_only') if k in v}
                  for v in spec['provenance'].values() if v.get('path')]
    return {'adapter': spec['adapter'], 'workbook_sha256': submission['workbook_sha256'],
            'input_cells': scalar_cells, 'structured_cells': structured, 'output_cells': spec['outputs'],
            'conventions': spec['inputs'], 'output_measure': spec['output_measure']}


# What the PDF export and the audit workbook are left of an analysis job's deadline.
EXPORT_RESERVE_SECONDS=150
# What the documentation step is left when the workbook's scenario
# recalculations decide whether to start another Excel run.
DOCUMENTATION_RESERVE_SECONDS=240


def issue_report(report, artifact_dir, event):
    """The report's deliverables, written only when its assessment issues it.

    A withheld or held report is a record and a note, never a PDF or an
    audit workbook: a file that exists gets sent on. For an issued report a
    broken exporter (missing browser, locked file) is recorded beside the
    finished analysis, never a failed job; the preview still renders it."""
    from report_templates import export_pdf
    verdict=report['assessment']
    if verdict['state']!='issued':
        event(('Not assessed, so no report was produced: ' if verdict['state']=='withheld' else
               'Validated; the report is held: ')+verdict['reasons'][0]['text'])
        return {'pdf_path':None,'pdf_error':None,'audit_path':None,'audit_error':None,'audit_check':None,
                'assessment_state':verdict['state']}
    event('Rendering and exporting the validation PDF')
    target=Path(artifact_dir)/(report['id']+'.pdf')
    pdf_error=None
    try: export_pdf(report,target)
    except Exception as exc: pdf_error=f"{type(exc).__name__}: {exc}"[:500]
    # The same run laid out in live Excel formulas, for an auditor to trace.
    event('Writing the audit workbook and calculating it in Excel')
    audit_target=target.with_suffix('.xlsx')
    audit_error=audit_check=None
    try:
        from audit_workbook import write_audit_workbook
        audit_check=write_audit_workbook(report,audit_target)['check']
    except Exception as exc: audit_error=f"{type(exc).__name__}: {exc}"[:500]
    return {'pdf_path':None if pdf_error else str(target),'pdf_error':pdf_error,
            'audit_path':None if audit_error else str(audit_target),'audit_error':audit_error,'audit_check':audit_check,
            'assessment_state':'issued'}


def pdf_stage(verdict, issued):
    if verdict['state']!='issued': return f"{verdict['state']}: {verdict['reasons'][0]['text']}"
    return f"failed: {issued['pdf_error']}" if issued.get('pdf_error') else 'generated'


def execute_documentation_job(store, identifier):
    """Write the documentation of a held report again, on its finished validation.

    No Excel and no identification: the held report's record is the input,
    exactly as the analysis left it. The result is a new report (reports are
    immutable) that supersedes the held one, issued only if its assessment
    now issues it."""
    import documentation_review
    from assessment import assess
    def event(message):
        update_job(store, identifier, lambda record: {'state': 'running',
            'events': [*record.get('events', []), {'at': now(), 'message': message}]})
    try:
        job=store.get('job',identifier)
        held=store.get('report',job['source_report_id'])
        validation=held['run']['validation']
        documented=held['submission']
        documentation={k:v for k,v in held['documentation'].items() if k!='tailoring'}
        event("Writing the documentation for this workbook and checking it against the run's record")
        left=(job.get('deadline_seconds') or 900)-EXPORT_RESERVE_SECONDS
        documentation=documentation_review.tailor(documentation, validation, store, documented, time_left=left)
        event(documentation_review.describe(documentation['tailoring']))
        verdict=assess(documented,validation,documentation)
        report=store.put('report',{**{k:v for k,v in held.items() if k not in ('id','created_at','assessment','documentation')},
                                 'documentation':documentation,'assessment':verdict,'supersedes':held['id'],'created_at':now()})
        issued=issue_report(report,Path(job['artifact_dir']),event)
        update_job(store, identifier, {'state':'completed','run_id':held['run'].get('id'),'report_id':report['id'],**issued,
                                       'validation_state':validation['state']})
        if documented.get('id'):
            try:
                store.transact('submission', documented['id'], lambda latest: {**latest, 'latest_report_id':report['id'],
                    'stages':{**latest.get('stages',{}),'pdf':pdf_stage(verdict,issued)}})
            except (KeyError, ValueError): pass
    except Exception as exc:
        try: update_job(store, identifier, {'state':'failed','error':str(exc) or type(exc).__name__})
        except (KeyError, ValueError): pass


def execute_analysis_job(store, identifier):
    """Always record a substantive report; blocked numerical checks remain visible."""
    from model_validation import run_validation
    from model_documentation import build_documentation
    from workbook_specification import flatten_inputs
    def event(message):
        update_job(store, identifier, lambda record: {'state': 'running',
            'events': [*record.get('events', []), {'at': now(), 'message': message}]})
    began=time.monotonic()
    try:
        job=store.get('job',identifier)
        submission=store.get('submission',job['submission_id'])
        event('Checking frozen workbook evidence and the extracted model specification')
        actual=inspect_workbook(submission['path'])
        if actual['workbook_sha256'] != submission['workbook_sha256']: raise ValueError('Workbook hash changed; upload a new revision')
        spec=submission['specification']
        binding=binding_for(submission)
        scalar_cells,structured=binding['input_cells'],binding['structured_cells']
        from model_validation import case_table_plan
        plan=case_table_plan(submission)
        documented=submission
        if plan:
            # A book of cases: the catalogue runs on one representative case,
            # recalculated in Excel through that row's own cells, and every
            # case is then held against its declared and computed values.
            documented=plan['submission']
            event(f"The workbook carries {len(plan['cases'])} cases; the full catalogue runs on "
                  f"{plan['representative']['label']}")
            rspec=documented['specification']
            binding={**binding,'input_cells':{**{k:v for k,v in scalar_cells.items() if k not in plan['case_cells']},
                                             **plan['case_cells']},
                     'output_cells':rspec['outputs'],'conventions':rspec['inputs']}
        # The live market, only where a reviewer named the live series: a fresh
        # snapshot every run, taken before any Excel time is spent.
        live=None
        if submission.get('live_market'):
            import live_market
            event("Taking the market for the live test: "+live_market.describe(submission['live_market'].get('series')))
            live=live_market.prepare(documented,submission['live_market'],artifacts=Path(job['artifact_dir']))
        event('Executing static, independent-pricing, Excel and model-behaviour tests')
        from model_validation import saved_inputs
        from workbook_execution import choice_lists, scenario_binding
        dspec=documented['specification']
        # The workbook's own drop-downs, so a choice the scenarios flip is
        # written in the workbook's vocabulary rather than the framework's.
        vocabulary=choice_lists(submission['path'],[m for k,m in binding['input_cells'].items() if isinstance(dspec['inputs'].get(k),str)])
        def recalculate(values):
            # Only what the scenario changes is written, in the workbook's own
            # spelling; the base run writes nothing and recalculates the
            # workbook as it was built. What cannot be written faithfully
            # raises NotWritable, and the scenario is not run in the workbook.
            call_binding,call_inputs=scenario_binding(binding,dspec['inputs'],values,dspec.get('provenance'),vocabulary)
            # The formula-driven inputs are read back in the same pass, so the
            # values the file saved can be confirmed against the recalculation.
            read={path:{'sheet':s['sheet'],'range':s.get('range') or s.get('cell')}
                  for path,s in saved_inputs(dspec).items()}
            # Every output's formula error is collected, so a scenario under
            # which the value itself fails says so, not the first Greek read.
            got=execute_workbook(submission['path'],call_binding,call_inputs,timeout=120,errors_as_values=True,
                                 **({'read_ranges':read} if read else {}))
            errors=got.get('errors') or {}
            if 'value' in errors:
                where=call_binding['output_cells']['value']
                others=sorted(k for k in errors if k!='value')
                shown=lambda text: text.split(': ',1)[1] if text.startswith('Excel formula error: ') else 'not a number'
                raise WorkbookNoValue(f"The workbook's value in {where['sheet']}!{where['cell']} is {shown(errors['value'])}"
                                 +(f"; so is {' and '.join(others)}" if len(others)==1 else
                                   f"; so are {', '.join(others[:-1])} and {others[-1]}" if others else ''))
            return got
        def read_cases(cells):
            return execute_workbook(submission['path'],{**binding,'input_cells':{},'structured_cells':[],'output_cells':cells},
                                    {},timeout=180,errors_as_values=True)
        validation=run_validation(submission,execute_excel=recalculate,reviewed_by=job.get('reviewed_by'),
                                  case_plan=plan,read_workbook_cases=read_cases if plan else None,
                                  excel_writable={m['path'] for m in structured if not m.get('read_only')},
                                  workbook_scenarios=True,
                                  # No scenario recalculation is started that could run the job past its deadline.
                                  time_left=lambda: (job.get('deadline_seconds') or 900)-(time.monotonic()-began)
                                                    -EXPORT_RESERVE_SECONDS-DOCUMENTATION_RESERVE_SECONDS,
                                  live_market=live)
        # Decided before a write-up is paid for: a run that can say nothing
        # about this workbook's numbers produces a note, not a report.
        from assessment import assess, withhold_reasons
        withheld=withhold_reasons(documented,validation)
        event('Writing model methodology, input provenance, test results and findings')
        # The card is resolved again NOW, not taken from the upload: a link
        # made after the workbook was submitted must reach the next document
        # without re-asking the agent. Nothing is created here; with no card
        # in the graph, the snapshot taken at upload stands.
        card, link = resolve_card(submission, create=False)
        if card:
            card_snapshot_id = store.snapshot(card)['id']
        else:
            card_snapshot_id = submission.get('card_snapshot_id')
            card = store.get('card_snapshot', card_snapshot_id)['card'] if card_snapshot_id else {}
            link = submission.get('card_link')
        documentation=build_documentation({**documented, 'card_link': link}, validation, card)
        documentation['knowledge_card']['snapshot_id'] = card_snapshot_id
        if job.get('reviewed_by'): documentation['governance']['reviewed_by']=job['reviewed_by']
        if plan:
            case_tests=[t for t in validation['tests'] if t['category']=='case_table']
            documentation['case_table']={
                'sheet':plan['sheet'],'header_row':plan['header_row'],'cases':len(plan['cases']),
                'representative':plan['representative']['label'],'declared_column':plan['declared_column'],
                'computed_column':plan['computed_column'],'columns':plan['columns'],
                'outcomes':dict(Counter(t['status'] for t in case_tests))}
        # The template and the card describe the model; this makes the document
        # describe the workbook, and checks it against the run's own record.
        # It never fails the job: without it the template is printed as it is,
        # and the report says so.
        import documentation_review
        if withheld:
            # Nothing to write about: no agent call is made for a report that
            # will not be produced.
            documentation={**documentation,'tailoring':{'version':documentation_review.VERSION,'at':now(),'state':'not_needed',
                                                        'reason':'The run is withheld: '+withheld[0]['text']}}
        else:
            event("Writing the documentation for this workbook and checking it against the run's record")
            # The PDF and the audit workbook still have to be written inside the
            # job's deadline; the agent gets what is left after their share.
            left=(job.get('deadline_seconds') or 900)-(time.monotonic()-began)-EXPORT_RESERVE_SECONDS
            documentation=documentation_review.tailor(documentation, validation, store, documented, time_left=left)
            event(documentation_review.describe(documentation['tailoring']))
        verdict=assess(documented,validation,documentation,withheld=withheld)
        dspec=documented['specification']
        run=store.put('pricing_run',{'mode':'analysis','state':validation['state'],'adapter':dspec['adapter'],
                                    'inputs':dspec['inputs'],'validation':validation,'comparisons':[],
                                    'blockers':dspec['input_issues'],'framework':validation['outputs'].get('base',{})})
        report=store.put('report',{'template':'model_validation','documentation':documentation,'run':run,
                                 'submission':{k:v for k,v in documented.items() if k not in ('formulas','workbook_evidence')},
                                 'assessment':verdict,'review_status':'Draft','created_at':now()})
        issued=issue_report(report,Path(job['artifact_dir']),event)
        reproduced=next((t['status']=='passed' for t in validation['tests'] if t['id']=='workbook_recalculation'),False)
        tested=validation.get('live_market')
        update_job(store, identifier, {'state':'completed','run_id':run['id'],'report_id':report['id'],**issued,
                                       'validation_state':validation['state'],'workbook_reproduced':reproduced,
                                       **({'live_market':{'state':tested.get('state'),'snapshot_sha256':(tested.get('snapshot') or {}).get('sha256')}}
                                          if tested else {})})
        store.transact('submission', submission['id'], lambda latest: {**latest,
            'latest_report_id':report['id'],
            'stages':{**latest.get('stages',{}),'documentation':documentation['completeness']['technical'],
                      'validation':validation['state'],'pdf':pdf_stage(verdict,issued)}})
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
