"""
tests/conftest.py - the suite-wide write barrier.

Measured before this existed: one full `python -m pytest` run appended 3.3 KB
to context_metrics.jsonl, 1.6 KB to quant_model_sources/research_log.jsonl and
8.8 KB to quant_model_sources/.research_debug/pipeline.jsonl. research_log.jsonl
is VERSION-CONTROLLED, so the suite left the working tree dirty every run and
the other two silently mixed test traffic into the operational telemetry that
context_metrics and the research audit trail are read from.

Individual fixtures already redirected the paths each test knew it would write
(isolated_graph_files, isolated_drafts, the RESEARCH_CACHE_DIR monkeypatches).
The leak was in the tests that write these sinks as a SIDE EFFECT - appending
metrics is something retrieve_context does on the way past, not something the
tool tests are about - so per-test redirection could never be complete. This
barrier is autouse and lives at the suite level for that reason: a new test
cannot forget it.

It does not replace the existing per-test fixtures. Those redirect the same
constants again, later, and win for the body of their test; both are undone at
teardown. Nothing here is read by any test, so redirecting the sinks changes no
assertion - it only changes where the bytes land.
"""

from __future__ import annotations

import pytest

import context_metrics
import quant_model_agent as qma
import quant_model_graph as qmg


@pytest.fixture(autouse=True)
def _no_repo_writes(tmp_path, monkeypatch):
    """Redirects every append-only sink the imported modules hold as a
    module-level constant into this test's tmp_path.

    Each is read from its defining module's globals at call time - including
    append_research_log, which quant_model_agent imports by NAME but which still
    resolves RESEARCH_LOG_PATH out of quant_model_graph - so patching the module
    attribute reaches every caller.
    """
    sink = tmp_path / "_sinks"
    sink.mkdir()

    monkeypatch.setattr(context_metrics, "CONTEXT_METRICS_PATH",
                        sink / "context_metrics.jsonl")
    monkeypatch.setattr(qmg, "RESEARCH_LOG_PATH", sink / "research_log.jsonl")
    monkeypatch.setattr(qma, "RESEARCH_PIPELINE_LOG", sink / "pipeline.jsonl")
    # Not leaking today only because nothing reaches a live collector offline.
    # They are the same class of sink, and a cache write is the first thing a
    # restored live path would do.
    monkeypatch.setattr(qma, "RESEARCH_CACHE_DIR", sink / "research_cache")
    monkeypatch.setattr(qma, "CONSENSUS_CACHE_DIR", sink / "consensus_cache")
    # A fresh draft now runs a targeted enrichment pass, which spawns live
    # specialists. The suite must never do that: it costs money and needs
    # network. Tests that mean to exercise enrichment inject their own runner.
    monkeypatch.setenv("QM_AUTO_ENRICH", "0")
