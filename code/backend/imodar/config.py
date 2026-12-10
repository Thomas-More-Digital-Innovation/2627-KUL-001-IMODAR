"""Runtime configuration (overridable through environment variables)."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")
WAREHOUSE_DIR = Path(os.getenv("IMODAR_WAREHOUSE") or PROJECT_ROOT / "warehouse")
DB_PATH = WAREHOUSE_DIR / "imodar.duckdb"
# Uploaded study files, kept so every import stays reproducible; never overwritten.
SOURCES_DIR = Path(os.getenv("IMODAR_SOURCES") or WAREHOUSE_DIR / "sources")
MAX_UPLOAD_MB = int(os.getenv("IMODAR_MAX_UPLOAD_MB", "500"))
# Athena downloads wait here until loaded; they sit next to the warehouse because loading needs its disk.
VOCABULARY_DIR = Path(os.getenv("IMODAR_VOCABULARIES") or WAREHOUSE_DIR / "vocabularies")
MAX_VOCAB_UPLOAD_MB = int(os.getenv("IMODAR_MAX_VOCAB_UPLOAD_MB", "4096"))

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3.8:27b")
OLLAMA_TIMEOUT_S = float(os.getenv("OLLAMA_TIMEOUT_S", "300"))
# Thinking improves SQL on hard questions but is slower; toggle in the UI.
OLLAMA_THINK = os.getenv("OLLAMA_THINK", "false").lower() == "true"
# Optional separate chat LLM endpoint (e.g. llama-server with tensor parallelism); defaults to Ollama.
LLM_URL = os.getenv("LLM_URL") or OLLAMA_URL
LLM_API_STYLE = os.getenv("LLM_API_STYLE", "ollama").lower()

# Semantic vector search (Qdrant + bge-m3)
QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6335")
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "omop_concepts")
# Standard concepts that column mappings are suggested from; separate from the planner's index.
QDRANT_CANDIDATE_COLLECTION = os.getenv("QDRANT_CANDIDATE_COLLECTION", "mapping_candidates")
CANDIDATE_VOCABULARIES = os.getenv("IMODAR_CANDIDATE_VOCABULARIES", "LOINC,SNOMED,Cancer Modifier,OncoTree").split(",")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "bge-m3:latest")
EMBEDDING_URL = os.getenv("EMBEDDING_URL") or OLLAMA_URL
EMBEDDING_API_STYLE = os.getenv("EMBEDDING_API_STYLE", "ollama").lower()
EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "1024"))
EMBEDDING_BATCH_SIZE = int(os.getenv("EMBEDDING_BATCH_SIZE", "256"))
EMBEDDING_CONCURRENCY = int(os.getenv("EMBEDDING_CONCURRENCY", "4"))
RERANK_URL = os.getenv("RERANK_URL", "").strip()
RERANK_MODEL = os.getenv("RERANK_MODEL", "bge-reranker-v2-m3")
USE_QDRANT = os.getenv("USE_QDRANT", "true").lower() == "true"

MAX_RESULT_ROWS = int(os.getenv("IMODAR_MAX_ROWS", "5000"))
QUERY_TIMEOUT_S = float(os.getenv("IMODAR_QUERY_TIMEOUT_S", "30"))
MAX_PLAN_ATTEMPTS = int(os.getenv("IMODAR_MAX_ATTEMPTS", "3"))
# Statistics come from result_summary; a large raw sample only tempts the model to compute its own.
SYNTH_MAX_ROWS = int(os.getenv("IMODAR_SYNTH_MAX_ROWS", "15"))
# Follow-ups see only the latest turns, with answers clipped, so long analyses keep prompts small.
FOLLOW_UP_TURNS = int(os.getenv("IMODAR_FOLLOW_UP_TURNS", "5"))
FOLLOW_UP_SUMMARY_CHARS = int(os.getenv("IMODAR_FOLLOW_UP_SUMMARY_CHARS", "1500"))

# Application database; the study warehouse above is separate. The default matches docker-compose.yml.
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://imodar:imodar@localhost:5432/imodar")

APP_SECRET_KEY = os.getenv("APP_SECRET_KEY", "")
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true").lower() != "false"
