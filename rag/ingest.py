
from langchain_community.document_loaders import PyPDFLoader

from langchain_text_splitters import (
    RecursiveCharacterTextSplitter
)

from langchain_community.vectorstores import (
    Chroma
)
from rag.chroma_embeddings import (
    ChromaOllamaEmbeddings
)

embeddings = (
    ChromaOllamaEmbeddings()
)

from pathlib import Path

pdfs = Path("docs").glob("*.pdf")
documents = []
for path in pdfs:
    loader = PyPDFLoader(str(path))
    documents.extend(loader.load())

splitter = RecursiveCharacterTextSplitter(
    chunk_size=1000,
    chunk_overlap=200
)

chunks = splitter.split_documents(
    documents
)


db = Chroma.from_documents(
    chunks,
    embeddings,
    persist_directory="./vectordb"
)

db.persist()