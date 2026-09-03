# agents/retrieval_agent.py

from urllib.parse import urlparse

from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

from llm import ask_claude_with_tools
from rag.consensus_client import domain_setting, is_configured, search_consensus, sjr_max_setting

from .base_agent import BaseAgent

# ORE's own hosts - the only sites the live web search is allowed to draw
# from. Not a general "reputable finance sites" allowlist: the point of
# this search is ORE's own stated methodology, not a second opinion from
# elsewhere, so it stays this narrow on purpose.
_ORE_ALLOWED_DOMAINS = ("opensourcerisk.org", "github.com")


def _on_allowed_domain(url):
    host = (urlparse(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in _ORE_ALLOWED_DOMAINS)


async def _ore_domain_guard(tool_name, tool_input, _context):
    """can_use_tool callback restricting the retrieval search to ORE's own
    domains. WebSearch calls get allowed_domains force-set on the way in
    (not just requested via the prompt) so every query is server-side
    restricted regardless of what the model asked for; WebFetch calls are
    allowed only when the URL's host is already one of those domains."""

    if tool_name == "WebSearch":
        return PermissionResultAllow(updated_input={**tool_input, "allowed_domains": list(_ORE_ALLOWED_DOMAINS)})

    if tool_name == "WebFetch":
        url = tool_input.get("url", "")
        if _on_allowed_domain(url):
            return PermissionResultAllow()
        return PermissionResultDeny(message=f"{url} is not on an allowed ORE documentation domain")

    return PermissionResultAllow()


# Retrieves relevant reference documentation for the identified product: a
# live web search scoped to the Open Source Risk Engine (ORE)'s own
# documentation, plus - when a Consensus API key is configured -
# peer-reviewed literature from Consensus.app restricted to reputable
# finance/economics journals (SJR quartile + field-of-study domain).
# Citation count is not used as a quality gate - it reflects a paper's
# age/popularity, not correctness - so it's shown for transparency only,
# never used to exclude a result.
class RetrievalAgent(BaseAgent):

    def __init__(self):
        super().__init__("Retrieval Agent", max_budget_usd=0.30)

    def run(self, context):

        print(f"\n[{self.name}] Running...")

        prompt = f"""Product: {context.product}
Underlying: {context.underlying}

Search the web for how the Open Source Risk Engine (ORE - opensourcerisk.org,
github.com/OpenSourceRisk/Engine) documents and prices this product. Search
and fetch results are restricted to those two domains only - a search or
fetch outside them will be blocked, so don't spend turns retrying one.

ORE's own reference documentation (userguide/products/methods) is PDF-only,
which cannot be fetched as readable text - rely on web search result
summaries instead of trying to fetch a .pdf URL directly. Only use WebFetch
for an HTML page (e.g. opensourcerisk.org, ORE's GitHub README/wiki). One
or two searches should be enough - do not keep retrying if results are thin.

Summarize what you find in plain prose, covering:
- the product definition
- the pricing model(s) ORE uses for it
- key modelling assumptions

If ORE does not document this product, say so plainly rather than guessing
or substituting a different source's methodology."""

        tool_calls, ore_context, usage = ask_claude_with_tools(
            prompt, "retrieval", [], model=self.model, max_turns=6,
            builtin_tools=["WebSearch", "WebFetch"], max_budget_usd=self.max_budget_usd,
            can_use_tool=_ore_domain_guard,
        )

        web_sources = [
            {
                "type": "web",
                "source": call_input.get("url") or call_input.get("query"),
                "page": None,
            }
            for name, call_input in tool_calls
            if name in ("WebSearch", "WebFetch")
        ]

        for name, call_input in tool_calls:
            if name in ("WebSearch", "WebFetch"):
                context.audit_trail.append(
                    {"agent": self.name, "web_lookup": call_input.get("url") or call_input.get("query")}
                )

        self.last_usage = usage
        context.audit_trail.append({"agent": self.name, "usage": usage})

        # Query Consensus for corroborating academic literature, restricted
        # to reputable journals. This is best-effort: no API key
        # configured, or a failed request, just means no consensus sources
        # get added - the ORE web search above still stands on its own.
        sjr_max = sjr_max_setting()
        domain = domain_setting()
        consensus_papers = search_consensus(context.product, sjr_max, domain) if is_configured() else []

        consensus_context = "\n\n".join(
            [
                f"[Consensus, Q{paper['sjr_best_quartile']} journal] {paper['title']} "
                f"({paper.get('publish_year', 'n.d.')}, {paper.get('journal_name') or 'unknown journal'}): "
                f"{paper['summary']}"
                for paper in consensus_papers
            ]
        )

        consensus_sources = [
            {
                "type": "consensus",
                "source": paper["title"],
                "page": None,
                "sjr_quartile": paper["sjr_best_quartile"],
                "citations": paper["citation_count"],
                "url": paper["url"],
            }
            for paper in consensus_papers
        ]

        # Combine retrieved passages into a single context string for the LLM.
        context.retrieved_context = "\n\n".join(
            part for part in [ore_context, consensus_context] if part
        )

        context.sources = web_sources + consensus_sources

        if is_configured():
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "consensus_sjr_max": sjr_max,
                    "consensus_domain": domain,
                    "consensus_sources_found": len(consensus_papers),
                }
            )
        else:
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "warning": "consensus_search_skipped",
                    "reason": "CONSENSUS_API_KEY not configured; using ORE web search only.",
                }
            )

        print("\nRETRIEVED CONTEXT")
        print("=" * 80)

        print(context.retrieved_context)

        print("=" * 80)

        return context
