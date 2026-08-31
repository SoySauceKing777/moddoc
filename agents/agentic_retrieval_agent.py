# agents/agentic_retrieval_agent.py
#
# Experimental agentic replacement for RetrievalAgent (agents/retrieval_agent.py).
# Pilot for the framework's move to genuine agentic stages: instead of a
# single hardcoded search, an LLM decides the query text and how strictly
# to filter for journal reputability (sjr_max/domain), judges whether the
# results are sufficient, and can retry with adjusted parameters - capped
# at a few iterations to bound cost.
#
# Deliberately Consensus-tool-only for this pilot - no local vectordb tool
# - to specifically test whether Consensus alone is a viable retrieval
# source. Expected risk (see PIPELINE.md-adjacent plan notes): Model Agent
# and Input Agent are grounded by docs/*_methodology.txt, which are
# ModDoc-specific documents Consensus's general academic literature is
# unlikely to reproduce - so this may show Model/Input Agent grounding
# degrade compared to the local-corpus path. That is an intended, useful
# finding of this experiment, not a bug to hide.

import anyio

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)

from rag.consensus_client import search_consensus

MAX_TOOL_CALLS = 3


def _build_search_tool(collected: list, call_log: list):
    """Build the Consensus search tool, closing over `collected` (every
    paper returned across all calls, deduped later) and `call_log` (the
    parameters used each call) so the agent's tool use can be reconstructed
    deterministically afterward - the agent's own final text is not trusted
    to reproduce context.sources/context.retrieved_context accurately.
    """

    @tool(
        "search_reputable_finance_papers",
        "Search Consensus.app for peer-reviewed finance/economics papers, restricted to "
        "reputable journals. sjr_max is a journal-quality ceiling: 1 = top quartile only "
        "(strictest), 4 = no filtering. domain is comma-separated field codes, e.g. "
        "'econ,bus' for finance. Citation count is NOT a quality signal here - do not use it "
        "to judge whether a result is good.",
        {"query": str, "sjr_max": float, "domain": str},
    )
    async def search_reputable_finance_papers(args):
        if len(call_log) >= MAX_TOOL_CALLS:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"Call limit ({MAX_TOOL_CALLS}) reached - no further searches allowed. "
                        "Summarize what you have so far.",
                    }
                ]
            }

        query = args["query"]
        sjr_max = int(args["sjr_max"])
        domain = args["domain"]

        papers = search_consensus(query, sjr_max=sjr_max, domain=domain)
        call_log.append({"query": query, "sjr_max": sjr_max, "domain": domain, "results": len(papers)})
        collected.extend(papers)

        if not papers:
            summary = "No results. Consider loosening sjr_max (e.g. to 3) or broadening domain."
        else:
            summary = "\n".join(
                f"- [Q{p['sjr_best_quartile']}] {p['title']} ({p.get('publish_year', 'n.d.')}, "
                f"{p.get('journal_name') or 'unknown journal'}): {p['summary'][:200]}"
                for p in papers
            )

        return {"content": [{"type": "text", "text": summary}]}

    return search_reputable_finance_papers


class AgenticRetrievalAgent:
    """Drop-in replacement for RetrievalAgent - same run(context) contract
    (context.retrieved_context, context.sources, audit_trail append) - but
    sourced entirely through an LLM-driven Consensus tool loop instead of a
    single hardcoded call. See module docstring for scope/rationale.
    """

    name = "Retrieval Agent"

    def run(self, context):
        print(f"\n[{self.name}] Running (agentic, Consensus-only)...")

        collected: list = []
        call_log: list = []
        search_tool = _build_search_tool(collected, call_log)

        anyio.run(self._agent_loop, context.product, search_tool)

        # Dedupe by URL (the agent may re-run overlapping queries across
        # retries), preserving first-seen order.
        seen = set()
        papers = []
        for paper in collected:
            key = paper.get("url") or paper.get("title")
            if key in seen:
                continue
            seen.add(key)
            papers.append(paper)

        context.retrieved_context = "\n\n".join(
            f"[Consensus, Q{p['sjr_best_quartile']} journal] {p['title']} "
            f"({p.get('publish_year', 'n.d.')}, {p.get('journal_name') or 'unknown journal'}): "
            f"{p['summary']}"
            for p in papers
        )

        context.sources = [
            {
                "type": "consensus",
                "source": p["title"],
                "page": None,
                "sjr_quartile": p["sjr_best_quartile"],
                "citations": p["citation_count"],
                "url": p["url"],
            }
            for p in papers
        ]

        context.audit_trail.append(
            {
                "agent": self.name,
                "mode": "agentic_consensus_only",
                "tool_calls": len(call_log),
                "call_log": call_log,
                "unique_sources_found": len(papers),
            }
        )

        print("\nRETRIEVED CONTEXT (agentic)")
        print("=" * 80)
        print(context.retrieved_context or "(none)")
        print("=" * 80)

        return context

    async def _agent_loop(self, product: str, search_tool):
        server = create_sdk_mcp_server(name="consensus", version="1.0.0", tools=[search_tool])

        options = ClaudeAgentOptions(
            mcp_servers={"consensus": server},
            allowed_tools=["mcp__consensus__search_reputable_finance_papers"],
            system_prompt=(
                "You are a research retrieval agent for a quantitative finance documentation "
                "tool. Given a financial product/topic, use your search tool to find relevant "
                "peer-reviewed literature from reputable finance/economics journals to support "
                "documenting how it's priced and modeled. Start with sjr_max=1 (top quartile) "
                "and domain='econ,bus'. If results are too few or not relevant enough, retry "
                "with a reformulated query or a looser sjr_max (up to 3) - but stop and finish "
                f"after at most {MAX_TOOL_CALLS} tool calls total, even if unsatisfied. Do not "
                "call the tool more than that. When done, briefly summarize what you found."
            ),
        )

        async with ClaudeSDKClient(options=options) as client:
            await client.query(
                f"Find reputable finance/economics literature relevant to pricing/modeling: {product}"
            )

            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, ToolUseBlock):
                            print(f"[{self.name}] tool call: {block.input}")
                        elif isinstance(block, TextBlock):
                            print(f"[{self.name}] agent: {block.text}")
                elif isinstance(message, ResultMessage):
                    print(f"[{self.name}] done - cost=${message.total_cost_usd:.6f} turns={message.num_turns}")
