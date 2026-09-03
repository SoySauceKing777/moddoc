from .ollama_embeddings import OllamaEmbeddings


# Adapter that exposes the Ollama embedding model in the format expected by Chroma.
class ChromaOllamaEmbeddings:

    def __init__(self):

        self.embedder = OllamaEmbeddings()

    def embed_documents(self, texts):

        # Embed a list of document chunks for indexing.
        return [self.embedder.embed(text) for text in texts]

    def embed_query(self, query):

        # Embed a user query for similarity search.
        return self.embedder.embed(query)