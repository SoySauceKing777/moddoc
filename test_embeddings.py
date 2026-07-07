from rag.ollama_embeddings import (
    OllamaEmbeddings
)

embedder = OllamaEmbeddings()

vector = embedder.embed(
    "European Put Option"
)

print(len(vector))
print(vector[:10])