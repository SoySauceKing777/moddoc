# rag/consensus_client.py
#
# Client for the Consensus.app academic search API
# (https://docs.consensus.app/api-reference/query-for-relevant-papers).
# Used to pull peer-reviewed literature into a run's retrieved context, on
# top of the ORE-domain web search in agents/retrieval_agent.py, restricted
# to reputable finance/economics journals - not restricted by citation
# count, which reflects a
# paper's age/popularity/field size rather than correctness and can
# actively penalize recent, correct work in a top journal that hasn't
# accumulated citations yet. Reputability is judged instead by SJR
# (SCImago Journal Rank) quartile and field-of-study domain, both supplied
# natively by the API.

import os

import requests

CONSENSUS_SEARCH_URL = "https://api.consensus.app/v1/search"

# SJR quartile ceiling: 1 = best quartile, 4 = worst. Default 2 admits the
# top half of journals by SJR rank ("reputable"), without being so strict
# (sjr_max=1) that a query returns too little.
DEFAULT_SJR_MAX = 2

# Field-of-study codes (comma-separated, per the API) covering finance:
# "econ" (Economics) and "bus" (Business).
DEFAULT_DOMAIN = "econ,bus"


def sjr_max_setting() -> int:
    """SJR quartile ceiling (1-4, 1 = best) a paper's journal must clear to
    be treated as reputable. Configurable via env var so it can be tuned
    per deployment without a code change.
    """

    raw = os.environ.get("CONSENSUS_SJR_MAX")

    if not raw:
        return DEFAULT_SJR_MAX

    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_SJR_MAX

    return value if 1 <= value <= 4 else DEFAULT_SJR_MAX


def domain_setting() -> str:
    """Comma-separated Consensus field-of-study codes to restrict search
    to. Configurable via env var so it can be tuned per deployment without
    a code change.
    """

    return os.environ.get("CONSENSUS_DOMAIN") or DEFAULT_DOMAIN


def is_configured() -> bool:
    return bool(os.environ.get("CONSENSUS_API_KEY"))


def search_consensus(query: str, sjr_max: int = None, domain: str = None, page_size: int = 10, timeout: int = 20) -> list:
    """Query Consensus for papers relevant to `query`, restricted to
    reputable journals via `sjr_max` (SJR quartile ceiling, 1 = best) and
    `domain` (field-of-study codes, e.g. "econ,bus" for finance) - both
    resolved from CONSENSUS_SJR_MAX/CONSENSUS_DOMAIN if not passed
    explicitly. Relevance ranking is Consensus's own; this client does not
    filter by citation count.

    Returns a list of dicts: title, url, authors, publish_year,
    journal_name, citation_count, sjr_best_quartile, takeaway/abstract.
    Returns [] - never raises - on missing API key or any request failure,
    since consensus enrichment is an optional addition on top of the local
    RAG corpus and must not take the whole retrieval step down with it.
    """

    api_key = os.environ.get("CONSENSUS_API_KEY")

    if not api_key or not query:
        return []

    try:
        response = requests.get(
            CONSENSUS_SEARCH_URL,
            headers={"x-api-key": api_key},
            params={
                "query": query,
                "sjr_max": sjr_max if sjr_max is not None else sjr_max_setting(),
                "domain": domain if domain is not None else domain_setting(),
                "page_size": page_size,
            },
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError):
        return []

    results = payload.get("results", [])

    return [
        {
            "title": paper.get("title"),
            "url": paper.get("url"),
            "authors": paper.get("authors") or [],
            "publish_year": paper.get("publish_year"),
            "journal_name": paper.get("journal_name"),
            "citation_count": paper.get("citation_count") or 0,
            "sjr_best_quartile": paper.get("sjr_best_quartile"),
            "summary": paper.get("takeaway") or paper.get("abstract") or "",
        }
        for paper in results
    ]
