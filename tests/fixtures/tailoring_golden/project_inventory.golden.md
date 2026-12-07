# Project Inventory

## AI and Data
### 1) Local RAG Job Tailor
**Domain:** Local retrieval-augmented generation tooling
**Role shape:** Solo engineer who owned design and delivery
**Technologies:** Python, ChromaDB, FastAPI, BAAI/bge-small-en-v1.5, SQL
**Core facts:**
- Built a local retrieval pipeline that indexes job and project notes with ChromaDB and BAAI/bge-small-en-v1.5 embeddings.
- Filtered 2,500 records locally before any model call, which cut model cost by 78%.
- Validated every model answer against a JSON contract and retried within a fixed attempt limit.

**Use when JD asks for:**
- RAG
- vector databases
- LLM cost control
