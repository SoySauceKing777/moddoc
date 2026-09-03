# test_retrieval.py

from rag.retriever import retriever

# Basic retrieval smoke test to confirm that the vector store returns relevant chunks.
query = "European put option"
docs = retriever.invoke(query)

print(f"Documents Retrieved: {len(docs)}\n")

for i, doc in enumerate(docs):
    print("=" * 70)
    print(f"Document {i+1}")
    print(doc.metadata)
    print("\n")
    print(doc.page_content[:1000])
    print("\n")
