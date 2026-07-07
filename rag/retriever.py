from langchain_community.vectorstores import (
    Chroma
)

from .chroma_embeddings import (
    ChromaOllamaEmbeddings
)

embeddings = (
    ChromaOllamaEmbeddings()
)

db = Chroma(
    persist_directory="./vectordb",
    embedding_function=embeddings
)

retriever = db.as_retriever(
    search_kwargs={"k": 3}
)