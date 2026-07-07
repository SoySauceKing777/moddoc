# agents/retrieval_agent.py

from rag.retriever import retriever


class RetrievalAgent:

    def run(self, context):

        print("\n[Retrieval Agent] Running...")

        docs = retriever.invoke(
            context.product
        )

        context.retrieved_context = "\n\n".join(
            [doc.page_content for doc in docs]
        )

        context.sources = [
            {
                "source": doc.metadata.get("source"),
                "page": doc.metadata.get("page")
            }
            for doc in docs
        ]

        return context