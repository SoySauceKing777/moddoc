from langchain_community.vectorstores import Chroma

from .chroma_embeddings import ChromaOllamaEmbeddings

# Create the embedding wrapper used to index and query document chunks.
embeddings = ChromaOllamaEmbeddings()

# Open the persisted Chroma vector database from disk.
db = Chroma(
    persist_directory="./vectordb",
    embedding_function=embeddings,
)

# Configure a retriever that returns the three most relevant chunks for a query.
retriever = db.as_retriever(search_kwargs={"k": 3})