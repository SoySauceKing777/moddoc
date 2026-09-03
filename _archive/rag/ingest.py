from pathlib import Path

from langchain_community.document_loaders import PyPDFLoader, TextLoader
from langchain_community.vectorstores import Chroma
from langchain_text_splitters import RecursiveCharacterTextSplitter

from rag.chroma_embeddings import ChromaOllamaEmbeddings

# Prepare the embedding model used to index the documents.
embeddings = ChromaOllamaEmbeddings()

documents = []

# Load every PDF and TXT file from the docs directory into memory.
for path in Path("docs").iterdir():
    # Handle PDF files
    if path.suffix.lower() == ".pdf":
        loader = PyPDFLoader(str(path))
        documents.extend(loader.load())
        
    # Handle Text files
    elif path.suffix.lower() == ".txt":
        # Encoding set to utf-8 to prevent read errors on different operating systems
        loader = TextLoader(str(path), encoding="utf-8") 
        documents.extend(loader.load())

# Split the documents into smaller chunks to improve retrieval quality.
splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)
chunks = splitter.split_documents(documents)

# Create or update the Chroma vector database with the embedded document chunks.
db = Chroma.from_documents(chunks, embeddings, persist_directory="./vectordb")
db.persist()