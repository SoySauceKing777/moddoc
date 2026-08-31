# agents/retrieval_agent.py

from rag.retriever import retriever
from rag.consensus_client import domain_setting, is_configured, search_consensus, sjr_max_setting


# Retrieves relevant reference documents for the identified product: the
# local vectordb corpus (product/ORE documentation), plus - when a
# Consensus API key is configured - peer-reviewed literature from
# Consensus.app restricted to reputable finance/economics journals (SJR
# quartile + field-of-study domain). Citation count is not used as a
# quality gate - it reflects a paper's age/popularity, not correctness -
# so it's shown for transparency only, never used to exclude a result.
class RetrievalAgent:

    def run(self, context):

        print("\n[Retrieval Agent] Running...")

        # Query the local vector database for documents related to the product.
        docs = retriever.invoke(context.product)

        local_context = "\n\n".join([doc.page_content for doc in docs])

        local_sources = [
            {
                "type": "local",
                "source": doc.metadata.get("source"),
                "page": doc.metadata.get("page"),
            }
            for doc in docs
        ]

        # Query Consensus for corroborating academic literature, restricted
        # to reputable journals. This is best-effort: no API key
        # configured, or a failed request, just means no consensus sources
        # get added - the local corpus retrieval above still stands on its
        # own.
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
            part for part in [local_context, consensus_context] if part
        )

        context.sources = local_sources + consensus_sources

        if is_configured():
            context.audit_trail.append(
                {
                    "agent": "Retrieval Agent",
                    "consensus_sjr_max": sjr_max,
                    "consensus_domain": domain,
                    "consensus_sources_found": len(consensus_papers),
                }
            )
        else:
            context.audit_trail.append(
                {
                    "agent": "Retrieval Agent",
                    "warning": "consensus_search_skipped",
                    "reason": "CONSENSUS_API_KEY not configured; using local document corpus only.",
                }
            )

        print("\nRETRIEVED CONTEXT")
        print("=" * 80)

        print(context.retrieved_context)

        print("=" * 80)

        return context
