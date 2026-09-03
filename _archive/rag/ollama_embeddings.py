import requests


# Wrapper around Ollama's embedding endpoint.
class OllamaEmbeddings:

    def __init__(self):
        self.model = "nomic-embed-text"

    def embed(self, text: str):

        # Send the text to the local Ollama embeddings API and return the vector.
        response = requests.post(
            "http://localhost:11434/api/embeddings",
            json={
                "model": self.model,
                "prompt": text,
            },
        )

        response.raise_for_status()

        return response.json()["embedding"]