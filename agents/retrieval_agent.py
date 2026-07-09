# agents/retrieval_agent.py

from rag.retriever import retriever


# Retrieves relevant reference documents for the identified product.
class RetrievalAgent:

    def run(self, context):

        print("\n[Retrieval Agent] Running...")



        # Query the vector database for documents related to the product.
        docs = retriever.invoke(context.product)

        # Combine retrieved passages into a single context string for the LLM.
        context.retrieved_context = "\n\n".join(
            [doc.page_content for doc in docs]
        )

        print("\nRETRIEVED CONTEXT")
        print("=" * 80)

        print(context.retrieved_context)

        print("=" * 80)

        # Capture document metadata so the final documentation can cite sources.
        context.sources = [
            {
                "source": doc.metadata.get("source"),
                "page": doc.metadata.get("page"),
            }
            for doc in docs
        ]

        return context