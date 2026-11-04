"""Generate the documentation for a set of workbooks into one folder, to hand on.

    python workbench_server.py                     # in another terminal
    python samples\\build_documentation_pack.py OUT WORKBOOK [WORKBOOK ...]

Each workbook goes through the running workbench exactly as a person would
put it through the page: it is uploaded, the identification agent reads it
(or its cached decision is reused), the reading check rebuilds it, and the
"Generate documentation and validation PDF" job runs. For every submission
the framework documented, OUT gets a folder holding

    <name>.xlsx               the workbook exactly as it was submitted
    <name> - audit.xlsx       the run rebuilt in live Excel formulas
    <name> - report.pdf       the documentation and validation report

grouped by model family, with README.md and manifest.json indexing them.
Run it again with the same OUT to resume: a workbook already documented
from the same bytes, with documentation tailored to it, is kept; the rest
are submitted again (a cached identification or documentation costs nothing).

Only submissions the framework itself identifies as in scope are documented:
by default the Black-Scholes family and the vanilla fixed/floating swap
(`--adapter` changes that). Nothing is approved on anyone's behalf: a reading
the check holds, or an identity that is only presumed, is listed with the
reason and left for a reviewer, unless `--reviewer` names the person who
takes responsibility for the presumed identities.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# The Black-Scholes family (Black-Scholes-Merton, Garman-Kohlhagen, forward
# Black) and the vanilla swap. Basis swaps and single legs share the swap
# family but are not vanilla swaps, so the swap is named by its adapter.
DEFAULT_FAMILIES = ("black_scholes",)
DEFAULT_ADAPTERS = ("fixed_float_irs",)
FAMILY_FOLDERS = {"black_scholes": "Black-Scholes family", "interest_rate_swap": "Vanilla interest rate swaps"}
# The reading-check states the workbench itself lets through to validation
# (`Workflow.READING_PROCEEDS`); `differs` and `incomplete` wait for a reviewer.
READING_PROCEEDS = ("confirmed", "not_checked", "not_checkable", "error")
TERMINAL = ("completed", "failed", "cancelled", "timed_out", "interrupted")


class Workbench:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}/api/workflow/"

    def _open(self, resource, payload=None, timeout=300):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.base + resource, data=data,
                                         headers={"Content-Type": "application/json"} if data else {})
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            try: body = json.loads(exc.read())
            except ValueError: body = {}
            if body.get("stale_server"):
                raise SystemExit(body["error"]) from exc
            raise RuntimeError(f"{resource}: {body.get('error') or exc}") from exc
        except urllib.error.URLError as exc:
            raise SystemExit(f"Could not reach {self.base}: {exc.reason}. "
                             f"Is `python workbench_server.py` running?") from exc

    def call(self, resource, payload=None):
        with self._open(resource, payload) as response:
            body = json.loads(response.read())
        if not body.get("ok"): raise RuntimeError(f"{resource}: {body.get('error')}")
        return body["result"]

    def download(self, resource, target):
        with self._open(resource, timeout=600) as response:
            target.write_bytes(response.read())


def wait(check, every=3):
    """Poll until `check` answers. There is no deadline here: the workbench
    enforces its own (the agent's timeout, the job's 900 seconds) and settles
    the record, and a wall clock would also count the hours a sleeping
    machine spends doing nothing. A server that stops ends the run instead."""
    while True:
        value = check()
        if value is not None: return value
        time.sleep(every)


def settled_reading(bench, identifier):
    """The submission once identification and its reading check have both finished."""
    def check():
        submission = bench.call(f"submission/{identifier}")
        state = (submission.get("reading_check") or {}).get("state")
        if submission.get("state") == "inferring" or state in (None, "running"): return None
        return submission
    return wait(check)


def safe(name):
    return re.sub(r"[^A-Za-z0-9 ._()-]", "_", name).strip() or "workbook"


def document(bench, path, *, out, in_scope, engines, reviewer):
    """One workbook through the workbench; the row the index prints."""
    row = {"workbook": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    submission = bench.call("submission", {"name": path.name, "content": base64.b64encode(path.read_bytes()).decode()})
    row["submission_id"] = submission["id"]
    submission = settled_reading(bench, submission["id"])
    adapter = (submission.get("adapter_candidates") or [None])[0]
    inference = submission.get("inference") or {}
    reading = submission.get("reading_check") or {}
    row.update(adapter=adapter, model=submission.get("inferred_model_name"), identity=submission.get("identity_basis"),
               reading_check=reading.get("state"),
               identification_usd=0.0 if inference.get("cached") else (inference.get("cost_usd") or 0.0))
    if inference.get("error"):
        # The agent never answered, so "no model" would be a claim nobody made.
        return {**row, "outcome": "not documented", "reason": f"Identification did not run: {inference['error']}"}
    if not in_scope(adapter):
        label = engines.get(adapter, {}).get("label") if adapter else None
        return {**row, "outcome": "out of scope",
                "reason": f"Identified as {label or adapter}" if adapter else "No registered model was identified"}
    if row["reading_check"] not in READING_PROCEEDS:
        offered = reading.get("alternatives") or []
        return {**row, "outcome": "held for review",
                "reason": f"The reading check is {row['reading_check']}: "
                          + "; ".join(reading.get("issues") or [reading.get("reason") or "see the workbench thread"])
                          + (f". {len(offered)} alternative reading(s) are offered in the workbench thread" if offered else "")}
    if row["identity"] != "established" and not reviewer:
        return {**row, "outcome": "held for review",
                "reason": f"The identity is {row['identity']}; a named reviewer must confirm it before it is validated"}
    job = bench.call(f"submission/{submission['id']}/analyse", {"reviewed_by": reviewer} if reviewer else {})
    job = wait(lambda: (lambda j: j if j["state"] in TERMINAL else None)(bench.call(f"job/{job['id']}")), every=5)
    if not job.get("report_id"):
        return {**row, "outcome": "not documented", "reason": f"The analysis job {job['state']}: {job.get('error') or ''}".strip()}
    report = bench.call(f"report/{job['report_id']}")
    verdict = report.get("assessment") or {"state": "issued", "reasons": []}
    if verdict["state"] != "issued":
        # The framework produced no report for this run: it is listed, with why
        # and what to do, and nothing is downloaded that could be sent on.
        return {**row, "outcome": "not assessed" if verdict["state"] == "withheld" else "held for documentation",
                "report_id": report["id"], "job_id": job["id"],
                "reason": "; ".join(f"{r['text']} ({r['action']})" for r in verdict["reasons"])}
    validation = report["run"]["validation"]
    documentation = report["documentation"]
    base = next((t for t in validation["tests"] if t["id"] == "base_valuation"), {})
    family = engines.get(adapter, {}).get("family")
    folder = out / FAMILY_FOLDERS.get(family, family or "other") / safe(path.stem)
    folder.mkdir(parents=True, exist_ok=True)
    stem = safe(path.stem)
    files = {"submission": folder / f"{stem}{path.suffix.lower()}",
             "audit": folder / f"{stem} - audit.xlsx", "report": folder / f"{stem} - report.pdf"}
    files["submission"].write_bytes(path.read_bytes())
    bench.download(f"report/{report['id']}/pdf", files["report"])
    bench.download(f"report/{report['id']}/xlsx", files["audit"])
    tailoring = documentation.get("tailoring") or {}
    return {**row, "outcome": "documented", "report_id": report["id"], "job_id": job["id"],
            "family": family, "currency": report["run"]["inputs"].get("currency"),
            "base_status": base.get("status"), "value": base.get("actual"),
            "validation": validation.get("state"), "counts": validation.get("counts") or {},
            "failed": [t["id"] for t in validation["tests"] if t["status"] == "failed"],
            "not_calculated": [t["id"] for t in validation["tests"] if t["status"] == "not_calculated"],
            "blocked": [t["id"] for t in validation["tests"] if t["status"] == "blocked"],
            "unassessed": [t["id"] for t in validation["tests"] if t["status"] == "unassessed"],
            "documentation": (documentation.get("completeness") or {}).get("technical"),
            "documentation_gaps": len((documentation.get("completeness") or {}).get("gaps") or []),
            "tailoring": tailoring.get("state"), "tailoring_reason": tailoring.get("reason"),
            "tailoring_usd": 0.0 if tailoring.get("cached") else (tailoring.get("cost_usd") or 0.0),
            "assessment": verdict.get("summary"),
            "open_gaps": [f"{g['area']}: {g['gap']}" for g in verdict.get("gaps") or [] if g["area"] != "Governance"],
            "files": {k: str(v.relative_to(out)).replace("\\", "/") for k, v in files.items()}}


def counts_text(counts):
    order = ("passed", "failed", "not_calculated", "blocked", "unassessed", "not_applicable")
    words = {"not_calculated": "not calculated by the workbook"}
    return ", ".join(f"{counts[k]} {words.get(k, k.replace('_', ' '))}" for k in order if counts.get(k))


def finished(row):
    """Documented, with the documentation written for this workbook rather than the bare template."""
    return row.get("outcome") == "documented" and row.get("tailoring") == "tailored"


def readme(rows, engines, built_at):
    documented = [r for r in rows if r["outcome"] == "documented"]
    lines = [
        "# Model documentation and validation pack", "",
        f"Generated by the ModDoc framework, {built_at[:10]}. Scope: the Black-Scholes family "
        "(Black-Scholes-Merton, Garman-Kohlhagen, forward Black) and vanilla fixed/floating interest rate swaps.", "",
        "Each workbook was submitted without saying which model it implements. The framework identified the model, "
        "priced the trade independently with QuantLib, recalculated the workbook in Excel, ran its validation "
        "catalogue and wrote the report. Every report is a draft for review.", "",
        "Each folder holds three files:", "",
        "- `<workbook>.xlsx` - the submission, exactly as submitted",
        "- `<workbook> - audit.xlsx` - the validation rebuilt in live Excel formulas; yellow cells are values copied "
        "from the run record, every other number is a formula",
        "- `<workbook> - report.pdf` - the model documentation and validation report; its executive summary "
        "lists the findings and everything the assessment did not establish, each with what would close it", "",
        "The framework produces no report for a run it cannot stand behind; those are listed at the end with the reason.", "",
        "| Folder | Model the framework identified | Value | Validation | Tests | Open gaps |",
        "|---|---|---|---|---|---|"]
    for r in sorted(documented, key=lambda r: (r["files"]["report"])):
        value = f"{r['value']:,.6f} {r.get('currency') or ''}".strip() if isinstance(r.get("value"), (int, float)) else "not priced"
        lines.append(f"| {r['files']['submission'].rsplit('/', 1)[0]}/ | "
                     f"{r.get('model') or engines.get(r['adapter'], {}).get('label', r['adapter'])} | "
                     f"{value} | {r['validation']} | {counts_text(r['counts'])} | "
                     f"{len(r.get('open_gaps') or []) if 'open_gaps' in r else 'not recorded'} |")
    flagged = [r for r in documented if r["failed"] or r.get("not_calculated") or r["blocked"] or r["unassessed"]]
    if flagged:
        lines += ["", "## Tests that did not pass", "",
                  "Each is explained in its report's test results and findings.", ""]
        for r in flagged:
            parts = [f"{k.replace('_', ' ')}: {', '.join(r[k])}" for k in ("failed", "not_calculated", "blocked", "unassessed") if r.get(k)]
            lines.append(f"- **{r['workbook']}** - " + "; ".join(parts))
    template = [r for r in documented if not finished(r)]
    if template:
        lines += ["", "## Reports printed from the general template", "",
                  "The documentation was not written for these workbooks; their reports carry the model "
                  "family's general text.", ""]
        lines += [f"- **{r['workbook']}** - {r.get('tailoring')}: {r.get('tailoring_reason') or 'no reason recorded'}"
                  for r in template]
    others = [r for r in rows if r["outcome"] != "documented"]
    if others:
        lines += ["", "## Submitted but not documented", ""]
        lines += [f"- **{r['workbook']}** - {r['outcome']}: {r['reason']}" for r in others]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path, help="the folder to create")
    parser.add_argument("workbooks", type=Path, nargs="+")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--family", action="append", help="a model family to document (repeatable)")
    parser.add_argument("--adapter", action="append", help="a single adapter to document (repeatable)")
    parser.add_argument("--reviewer", help="the person who confirms presumed identities; none by default")
    args = parser.parse_args()
    manifest = args.out / "manifest.json"
    # A pack is resumed, never overwritten blindly: a workbook already
    # documented (and tailored) from the same bytes is kept as it is, and
    # everything else is submitted again.
    previous = json.loads(manifest.read_text(encoding="utf-8"))["submissions"] if manifest.exists() else []
    if args.out.exists() and any(args.out.iterdir()) and not manifest.exists():
        raise SystemExit(f"{args.out} already holds files that are not a pack; name a new folder")
    families = set(args.family or DEFAULT_FAMILIES)
    adapters = set(args.adapter or DEFAULT_ADAPTERS)
    bench = Workbench(args.port)
    engines = bench.call("engines")
    in_scope = lambda adapter: adapter in adapters or engines.get(adapter, {}).get("family") in families
    args.out.mkdir(parents=True, exist_ok=True)
    built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = [r for r in previous if r["workbook"] not in {p.name for p in args.workbooks}]
    for path in args.workbooks:
        print(f"-- {path.name}", flush=True)
        kept = next((r for r in previous if r["workbook"] == path.name and finished(r)
                     and r.get("sha256") == hashlib.sha256(path.read_bytes()).hexdigest()), None)
        if kept:
            rows.append(kept)
            print("   already documented; kept", flush=True)
            continue
        started = time.monotonic()
        try:
            row = document(bench, path, out=args.out, in_scope=in_scope, engines=engines, reviewer=args.reviewer)
        except RuntimeError as exc:  # one refused workbook is a row, not the end of the pack
            row = {"workbook": path.name, "outcome": "not documented", "reason": str(exc)}
        row["elapsed_seconds"] = round(time.monotonic() - started)
        rows.append(row)
        print(f"   {row['outcome']}: " + (f"{row.get('adapter')} {row.get('validation')} {counts_text(row.get('counts') or {})}"
                                          if row["outcome"] == "documented" else row.get("reason", "")) +
              f" ({row['elapsed_seconds']}s)", flush=True)
        # Written after every workbook, so an interrupted run still indexes what it finished.
        manifest.write_text(json.dumps({"built_at": built_at, "reviewer": args.reviewer,
                                                            "families": sorted(families), "adapters": sorted(adapters),
                                                            "submissions": rows}, indent=1, default=str), encoding="utf-8")
        (args.out / "README.md").write_text(readme(rows, engines, built_at), encoding="utf-8")
    spend = sum((r.get("identification_usd") or 0) + (r.get("tailoring_usd") or 0) for r in rows)
    print(f"\n{sum(r['outcome'] == 'documented' for r in rows)}/{len(rows)} documented into {args.out}; "
          f"agent spend ${spend:.2f}")


if __name__ == "__main__":
    main()
