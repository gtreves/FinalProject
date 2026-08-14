"""Shared application configuration (API, auth, MCP, RAG, memory)."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

DATA_DIR = PROJECT_ROOT / "data"

# Filesystem path to the SQLite store database. `database/init_db.py` reads the
# same variable so the schema is created wherever the app will look for it.
STORE_DB_PATH = Path(
    os.getenv("STORE_DB_PATH") or PROJECT_ROOT / "database" / "store.db"
).expanduser()

CHROMA_HOST = os.getenv("CHROMA_HOST", "127.0.0.1")
CHROMA_PORT = int(os.getenv("CHROMA_PORT", "8000"))

COLLECTION_NAME = "policy_docs"
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
DEFAULT_TOP_K = int(os.getenv("DEFAULT_TOP_K", "3"))

ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5")
# Retries after a failed Anthropic call (4 attempts total when this is 3).
# Transient errors (timeouts, 429, 5xx) are retried; most 4xx are not.
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "3"))
LLM_RETRY_BASE_DELAY_SECONDS = float(
    os.getenv("LLM_RETRY_BASE_DELAY_SECONDS", "0.5")
)
API_HOST = os.getenv("API_HOST", "127.0.0.1")
API_PORT = int(os.getenv("API_PORT", "8080"))

# Conversation memory: "sqlite" (default, store.db) or "memory" (process-local).
CONVERSATION_MEMORY_BACKEND = os.getenv(
    "CONVERSATION_MEMORY_BACKEND", "sqlite"
).strip().lower()
CONVERSATION_MAX_MESSAGES = int(os.getenv("CONVERSATION_MAX_MESSAGES", "20"))

JWT_SECRET = os.getenv("JWT_SECRET")
if not JWT_SECRET:
    raise RuntimeError(
        "JWT_SECRET is not set. Add a JWT_SECRET value to your .env file "
        "(e.g. `python -c \"import secrets; print(secrets.token_urlsafe(32))\"`). "
        "A shared, publicly-known secret would let anyone forge valid customer JWTs."
    )
JWT_ISSUER = os.getenv("JWT_ISSUER", "finalproject-auth")
JWT_AUDIENCE = os.getenv("JWT_AUDIENCE", "mcp-support-server")
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "60"))

# Email-only login is intentional for this project (no password). Throttle and
# pad responses so the endpoint is not a free email-oracle / Haiku spend path.
LOGIN_RATE_LIMIT_REQUESTS = int(os.getenv("LOGIN_RATE_LIMIT_REQUESTS", "10"))
LOGIN_RATE_LIMIT_WINDOW_SECONDS = float(
    os.getenv("LOGIN_RATE_LIMIT_WINDOW_SECONDS", "60")
)
LOGIN_MIN_DURATION_MS = int(os.getenv("LOGIN_MIN_DURATION_MS", "150"))

MCP_SERVER_HOST = os.getenv("MCP_SERVER_HOST", "127.0.0.1")
MCP_SERVER_PORT = int(os.getenv("MCP_SERVER_PORT", "8091"))
MCP_SERVER_URL = os.getenv(
    "MCP_SERVER_URL",
    f"http://{MCP_SERVER_HOST}:{MCP_SERVER_PORT}",
)
# How long the API keeps the Anthropic-shaped MCP tool schema list before
# re-calling list_tools(). The per-request MCP session is still opened.
MCP_TOOLS_CACHE_TTL_SECONDS = float(os.getenv("MCP_TOOLS_CACHE_TTL_SECONDS", "60"))
