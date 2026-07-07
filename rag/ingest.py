from pathlib import Path

from langchain_community.document_loaders import PyPDFLoader
from langchain_community.vectorstores import Chroma
from langchain_text_splitters import RecursiveCharacterTextSplitter

from rag.chroma_embeddings import ChromaOllamaEmbeddings

# Prepare the embedding model used to index the documents.
embeddings = ChromaOllamaEmbeddings()

# Load every PDF from the docs directory into memory.
pdfs = Path("docs").glob("*.pdf")
documents = []
for path in pdfs:
    loader = PyPDFLoader(str(path))
    documents.extend(loader.load())

# Split the documents into smaller chunks to improve retrieval quality.
splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)
chunks = splitter.split_documents(documents)

# Create or update the Chroma vector database with the embedded document chunks.
db = Chroma.from_documents(chunks, embeddings, persist_directory="./vectordb")
db.persist()