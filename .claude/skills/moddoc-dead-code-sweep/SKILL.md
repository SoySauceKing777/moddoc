---
name: moddoc-dead-code-sweep
description: Sweep the ModDoc repo for code unreachable from framework.py, app.py or the webapp, archive it (never delete), relocate real pytest suites, and verify with a full webapp run-through. Use for: clean up the directory, remove dead code, declutter, unused files.
---

# ModDoc dead-code sweep

Goal: a root directory that is easy to navigate, where every remaining Python file
is reachable from a real entry point. Nothing is ever deleted — dead code moves to
`_archive/`, and a live webapp run-through decides whether the move was safe.

## Non-negotiables

1. **Never delete.** Every removal is a move into `_archive/`, mirroring the
   original path (`agents/foo.py` → `_archive/agents/foo.py`).
2. **Commit first.** Before moving anything, confirm `git status` is clean and the
   HEAD commit is current. If there are uncommitted changes, stop and say so.
3. **Uncertain means keep.** If a file's reachability can't be proven either way,
   it stays. Report it as uncertain rather than archiving it.
4. **The smoke test is the gate.** If the post-sweep run-through fails, stop the
   sweep, find the file that broke it, restore it, and report.

## Step 1 — Map what is actually live

Roots (anything reachable from these is LIVE):

- `app.py` — CLI entry point
- `webapp/main.py` — FastAPI app; also `webapp/static/app.js`, which names the
  `/api/...` endpoints the backend must keep
- `framework.py` — the pipeline orchestrator every agent hangs off
- `quantlib_index/cli.py` — standalone index-building CLI, invoked by hand
- `ssl_bootstrap.py`, `context.py`, `llm.py` — imported by the roots

Build the transitive import closure from those roots. Then, before trusting it,
search for **references that are not imports** — these are what make a naive sweep
dangerous here:

- module or class names passed as strings (`getattr`, `importlib`, registries,
  agent dispatch tables)
- data files read by path at runtime: `ontology/vocab.ttl`, `quantlib_index/index.json`,
  `quantlib_index/corpus.json`, `docs/*.txt`, `vectordb/`, `.env` keys
- names referenced from `webapp/static/app.js` or `index.html`
- anything named in `requirements.txt` extras or `README.md` usage instructions

A file with zero import references but a string reference is LIVE.

Classify every `.py` file as **LIVE**, **DEAD**, or **UNCERTAIN**, and write the
reasoning down — one line per file, naming the referrer for LIVE files and stating
what was searched for DEAD ones.

## Step 2 — Intra-file dead code

Inside LIVE modules, look for functions and classes with no reference anywhere in
the repo (including `webapp/static/app.js` and the tests being kept). Treat these
more conservatively than whole files: archive a removed function's source into
`_archive/snippets/<module>.md` with its original location, so it is recoverable.
Skip anything that looks like a deliberate public helper (`__init__.py` exports,
functions named in the README or docstrings of other modules).

## Step 3 — Tests

Split the root `test_*.py` files two ways:

- **Real pytest suites for live code** → move into `tests/` (create it, plus an
  empty `tests/__init__.py` only if imports need it). A real suite has `assert`
  statements or `pytest` constructs and targets a module classified LIVE.
- **Ad-hoc scratch scripts** → `_archive/tests/`. Signs: no assertions, prints
  results for eyeballing, a `__main__` block that just runs something once, or a
  target that is being archived in this sweep.

After moving, run the kept suites and confirm they still pass from the new
location (imports often break on the move — fix the imports, don't skip the test).

## Step 4 — Docs and notes: flag only

Do **not** move markdown or docs. Read every `*.md` in the root and report which
ones describe code that is being archived, or work that is finished, so the user
can decide. Say what is stale about each one in a sentence. Leave `README.md`,
`requirements.txt`, and anything under `docs/` in place.

Caches (`__pycache__/`, `.pytest_cache/`), `output/`, `audit_logs/` and
`retrieval_cache/` are out of scope for this sweep — leave them alone.

## Step 5 — The run-through (this is the gate)

After the moves, in this order. Stop at the first failure.

1. **Import check** — every remaining module imports cleanly:
   `python -c "import pathlib,importlib; [importlib.import_module(str(p.with_suffix('')).replace('\\','.').replace('/','.')) for p in pathlib.Path('.').rglob('*.py') if '_archive' not in str(p) and '.venv' not in str(p)]"`
   (adjust for the venv: on Windows use `.venv\Scripts\python`.)
2. **CLI entry** — `python -c "import app"` is not enough because `app.py` prompts
   on import; instead check `python -c "import framework, excel_export, pricing.irs"`.
3. **Webapp boots** — start `python -m uvicorn webapp.main:app --port 8765`, then
   `GET /api/health` returns `{"status": "ok"}`.
4. **Full run-through in the browser** — open `http://localhost:8765`, submit a
   real prompt (a vanilla European equity option is the reliable one), accept the
   autofetched inputs, and confirm the run reaches `completed` with documentation
   rendered and the `.xlsx` export downloading. A boot that succeeds but a run that
   dies mid-pipeline is exactly the failure this sweep can cause, so do not skip it.
5. **Kept tests pass** — `python -m pytest tests/`.

## Step 6 — On failure: find the file, restore it

If any gate fails, do not roll the whole sweep back blindly. Read the traceback:
it almost always names the missing module directly. Restore that one file from
`_archive/` to its original path, re-run the failing gate, and repeat. When it
passes, record in the report **why that file looked dead** — usually a dynamic
reference the import scan missed — and re-check whether other archived files are
referenced the same way.

If the traceback doesn't name a file, restore the archived files in reverse order
of confidence (most-uncertain first), re-testing after each.

## Step 7 — Report

Write `_archive/ARCHIVE_MANIFEST.md` containing, for each archived item: original
path, one-line reason, and the exact command to restore it. Then tell the user, in
the chat:

- how many files moved, and the new root listing
- which tests were kept and where they now live
- the stale-docs list, flagged for their decision
- anything classified UNCERTAIN and left in place, with what would settle it
- the run-through result

## Working on the user's machine

The repo lives at `C:\Users\TafaraKanyemba\Desktop\ModDoc`. When running inside
Claude Code the shell is already in the repo, so do the work directly. When
running from a session that reaches the machine over a bridge, do the moves,
test runs and uvicorn there rather than staging files just to read them; if only
staging is available, produce the classification and the exact move commands and
hand them over rather than pretending the sweep completed.

`git mv` into `_archive/` is the mechanism — consistent with rule 1, and it keeps
the file history intact.

## Repo landmarks (verify, don't trust)

As of the last sweep the tree looked like this. Re-derive rather than assuming:

- roots: `app.py`, `webapp/main.py`, `framework.py`, `context.py`, `llm.py`,
  `excel_export.py`, `ssl_bootstrap.py`
- `agents/` — twelve agents, all instantiated in `ModDocFramework.__init__`;
  an agent missing from that constructor is a strong DEAD candidate
- `pricing/` — `blackscholes`, `irs`, `irs_closed_form`, `closed_form`, `curves`,
  `engine`, `validation`
- `rag/`, `ontology/`, `market_data/`, `quantlib_index/`, `utils/`
- `webapp/` — `main.py`, `run_manager.py`, `schemas.py`, `static/`
- root `test_*.py`: blackscholes, embeddings, excel_export, ontology,
  planner_agent, quantlib_index, retrieval, validation
