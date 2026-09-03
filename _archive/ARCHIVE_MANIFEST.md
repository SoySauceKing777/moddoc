# Archive manifest — moddoc-dead-code-sweep

Sweep run: 2026-09-03. Baseline commit: `845b8b2` (checkpoint commit made
immediately before this sweep to give it a clean git state to work from).

The sweep itself never deletes — every entry below started as a `git mv`. The
superseded local-RAG stack was subsequently **permanently deleted** at the
user's explicit request (same day), rather than kept restorable. It remains
recoverable only via git history, not via a restore command in this file —
see the note at the end of this section.

## Deleted — superseded local-RAG stack (`rag/`)

`agents/retrieval_agent.py` no longer imported any of these as of the sweep;
its retrieval strategy had moved to a live ORE-domain web search
(`llm.ask_claude_with_tools`) plus `rag/consensus_client.py` (Consensus.app
API) — no local vector store was queried anywhere in the pipeline. The sweep
archived them to `_archive/rag/`; on explicit user instruction they were then
deleted outright with `git rm`, along with the `vectordb/` data directory
those modules read/wrote and the now-unused `langchain`/`langchain-community`/
`chromadb`/`sentence-transformers`/`transformers`/`torch`/`pypdf` entries in
`requirements.txt`.

| Original path | Reason it was dead | Recovery |
|---|---|---|
| `rag/retriever.py` | Zero import references from any live module; only referenced by the ad-hoc `test_retrieval.py` (also deleted). | `git show <pre-deletion-sha>:_archive/rag/retriever.py` |
| `rag/chroma_embeddings.py` | Imported only by `rag/retriever.py` and `rag/ingest.py`, both dead. | `git show <pre-deletion-sha>:_archive/rag/chroma_embeddings.py` |
| `rag/ollama_embeddings.py` | Imported only by `rag/chroma_embeddings.py` (dead) and the ad-hoc `test_embeddings.py` (also deleted). | `git show <pre-deletion-sha>:_archive/rag/ollama_embeddings.py` |
| `rag/ingest.py` | Offline corpus-ingestion script for the local vectordb; not imported by any live module or invoked by any live entry point. | `git show <pre-deletion-sha>:_archive/rag/ingest.py` |
| `vectordb/` (data dir) | Chroma persistent store written only by the two files above; nothing else read or wrote it. | `git show <pre-deletion-sha>:vectordb/...` per file |

`<pre-deletion-sha>` is the commit before the deletion commit that removed
these paths — `git log --diff-filter=D -- _archive/rag` to find it, since a
plain `git log` on the deleted path stops there.

`rag/__init__.py` and `rag/consensus_client.py` stay in place — `consensus_client`
is imported live by `agents/retrieval_agent.py`.

## Ad-hoc scratch scripts targeting the deleted modules

Also deleted (not restorable via this manifest, same as above):

| Original path | Reason it was dead |
|---|---|
| `test_retrieval.py` | No assertions — prints retrieved chunks for eyeballing. Targeted `rag.retriever`. |
| `test_embeddings.py` | No assertions — prints an embedding vector for eyeballing. Targeted `rag.ollama_embeddings`. |

## Relocated (not archived) — real pytest suites for live code

Moved from repo root into `tests/` (with a new empty `tests/__init__.py`, needed
because these suites do repo-root-absolute imports like
`from pricing.blackscholes import ...` — without `tests/__init__.py`, pytest's
default rootdir-insertion would put `tests/` itself on `sys.path` instead of
the repo root, and every one of these imports would fail):

- `test_blackscholes.py` → `tests/test_blackscholes.py`
- `test_excel_export.py` → `tests/test_excel_export.py`
- `test_ontology.py` → `tests/test_ontology.py`
- `test_planner_agent.py` → `tests/test_planner_agent.py`
- `test_quantlib_index.py` → `tests/test_quantlib_index.py`
- `test_validation.py` → `tests/test_validation.py`

To restore the pre-sweep layout: `git mv tests/test_X.py test_X.py` for each,
then remove `tests/__init__.py` and the (now empty) `tests/` directory.

## Intra-file dead code (Step 2)

None found. A repo-wide reference scan of every top-level function/class in
every LIVE module surfaced only two false positives — `webapp/main.py`'s
`get_run` and `export_workbook` — which are FastAPI route handlers wired via
`@app.get(...)` decorators, not by name reference, so they were left alone.

## Everything else

Every other `.py` file in the repo (`agents/` in full — all twelve agents
instantiated in `ModDocFramework.__init__` plus `base_agent.py`; all of
`pricing/` — statically imported *and* dynamically discovered via
`pricing/engine.py`'s `pkgutil.iter_modules` engine registry, so no file in
that package can be dead without also breaking engine discovery;
`quantlib_index/` in full, including `build_index.py`/`harvest.py`/
`introspect.py`, which are hand-invoked per `quantlib_index/README.md` rather
than imported by a root; `ontology/` in full; `market_data/`, `utils/`,
`webapp/`) was classified LIVE and left in place.
