from rag.ollama_embeddings import OllamaEmbeddings

# Simple smoke test for the embedding service.
embedder = OllamaEmbeddings()

vector = embedder.embed("European Put Option")

print(len(vector))
print(vector[:10])