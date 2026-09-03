# Archive manifest — moddoc-dead-code-sweep

Sweep run: 2026-09-03. Baseline commit: `845b8b2` (checkpoint commit made
immediately before this sweep to give it a clean git state to work from).

Nothing was deleted. Every entry below is a `git mv`; restoring is a second
`git mv` back to the original path.

## Dead modules — superseded local-RAG stack (`rag/`)

`agents/retrieval_agent.py` no longer imports any of these. Its retrieval
strategy moved to a live ORE-domain web search (`llm.ask_claude_with_tools`)
plus `rag/consensus_client.py` (Consensus.app API) — no local vector store is
queried anywhere in the current pipeline. `README.md` and `PIPELINE.md` still
describe the old "local vectordb + Consensus" design; see the stale-docs note
below.

| Original path | Reason | Restore |
|---|---|---|
| `rag/retriever.py` | Zero import references from any live module; only referenced by the ad-hoc `test_retrieval.py` (also archived) and by stale prose in README.md/PIPELINE.md. | `git mv _archive/rag/retriever.py rag/retriever.py` |
| `rag/chroma_embeddings.py` | Imported only by `rag/retriever.py` and `rag/ingest.py`, both dead. | `git mv _archive/rag/chroma_embeddings.py rag/chroma_embeddings.py` |
| `rag/ollama_embeddings.py` | Imported only by `rag/chroma_embeddings.py` (dead) and the ad-hoc `test_embeddings.py` (also archived). | `git mv _archive/rag/ollama_embeddings.py rag/ollama_embeddings.py` |
| `rag/ingest.py` | Offline corpus-ingestion script for the local vectordb; not imported by any live module or invoked by any live entry point. | `git mv _archive/rag/ingest.py rag/ingest.py` |

`rag/__init__.py` and `rag/consensus_client.py` stay in place — `consensus_client`
is imported live by `agents/retrieval_agent.py`.

## Ad-hoc scratch scripts targeting archived modules

| Original path | Reason | Restore |
|---|---|---|
| `test_retrieval.py` | No assertions — prints retrieved chunks for eyeballing. Targets `rag.retriever`, now archived above. | `git mv _archive/tests/test_retrieval.py test_retrieval.py` |
| `test_embeddings.py` | No assertions — prints an embedding vector for eyeballing. Targets `rag.ollama_embeddings`, now archived above. | `git mv _archive/tests/test_embeddings.py test_embeddings.py` |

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
