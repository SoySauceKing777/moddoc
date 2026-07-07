from .ollama_embeddings import (
    OllamaEmbeddings
)


class ChromaOllamaEmbeddings:

    def __init__(self):

        self.embedder = (
            OllamaEmbeddings()
        )

    def embed_documents(
            self,
            texts):

        return [
            self.embedder.embed(text)
            for text in texts
        ]

    def embed_query(
            self,
            query):

        return self.embedder.embed(query)