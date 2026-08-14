# Store Support Agent

A multi-user customer support agent with an agentic loop (Claude + MCP tools + conversation memory), policy RAG via ChromaDB, and both a web UI and CLI.

## Architecture

```
Web UI / CLI  →  FastAPI (:8080)  →  Agent loop (AsyncAnthropic)
                      │                      │
                      │                      ├── Conversation memory (SQLite, 20 msgs)
                      │                      └── MCP client
                      │                               │
                      └───────────────────────────────┘
                                                      ▼
                                            FastMCP server (:8091)
                                                      │
                                    ┌─────────────────┴─────────────────┐
                                    ▼                                   ▼
                              SQLite store.db                    Chroma (:8000)
                              (customers, orders,                  (policy RAG)
                               support_tickets)
```

## Requirements

- Python 3.11+
- Anthropic API key
- ~2 GB disk for Python dependencies (includes PyTorch for embeddings)

## Quick start (local)

### 1. Install dependencies

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS / Linux
pip install -r requirements.txt
```

### 2. Configure environment

```bash
copy .env.example .env          # Windows
# cp .env.example .env          # macOS / Linux
```

Edit `.env` and set:

- `ANTHROPIC_API_KEY` — your Anthropic key
- `JWT_SECRET` — generate with:
  ```bash
  python -c "import secrets; print(secrets.token_urlsafe(32))"
  ```

### 3. Start services (in order)

Open separate terminals for each step:

```bash
# 1. Create the SQLite store (run once; re-running wipes existing data)
python database/init_db.py

# 2. Start Chroma vector DB
python scripts/run_chroma.py

# 3. Index policy documents (run once, or again with --force)
python scripts/build_index.py

# 4. Start the MCP server (database + RAG tools)
python scripts/run_mcp_server.py

# 5. Start the API + web UI
python scripts/run_api.py
```

### 4. Chat

| Interface | URL / command |
|-----------|---------------|
| **Web UI** | http://127.0.0.1:8080/ui/ |
| **CLI** | `python scripts/cli_chat.py` |
| **CLI (with email)** | `python scripts/cli_chat.py --email m.chen@email.com` |

Login is email-only (demo auth). Sample customers are seeded by `init_db.py`; check `database/init_db.py` for addresses like `m.chen@email.com`.

## Quick start (Docker)

### 1. Configure environment

Create `.env` from `.env.example` and set `ANTHROPIC_API_KEY` and `JWT_SECRET`.

### 2. Start all services

```bash
docker compose up --build
```

This starts Chroma, initializes the store database (first run only), builds the policy index, and runs the MCP server and API.

| Service | URL |
|---------|-----|
| Web UI | http://localhost:8080/ui/ |
| API health | http://localhost:8080/health |
| Chroma | http://localhost:8000 |
| MCP | http://localhost:8091 |

To rebuild the policy index after changing documents:

```bash
docker compose run --rm index python scripts/build_index.py --force
```

## Configuration

Key settings in `.env` (see `.env.example` for the full list):

| Variable | Default | Description |
|----------|---------|-------------|
| `ANTHROPIC_MODEL` | `claude-haiku-4-5` | Claude model for the agent loop |
| `LLM_MAX_RETRIES` | `3` | Retries after a failed Anthropic LLM call |
| `CONVERSATION_MEMORY_BACKEND` | `sqlite` | `sqlite` (persistent) or `memory` (ephemeral) |
| `CONVERSATION_MAX_MESSAGES` | `20` | Max user+assistant messages kept per customer |
| `API_PORT` | `8080` | FastAPI port |
| `MCP_SERVER_PORT` | `8091` | MCP server port |
| `CHROMA_PORT` | `8000` | Chroma server port |

## API endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | `/auth/login` | Email login → JWT |
| POST | `/ask` | Ask a question (sync response) |
| WS | `/ws/chat` | Streaming chat (Web UI) |
| DELETE | `/conversation` | Clear conversation history |
| GET | `/health` | Health check |

## Running tests

```bash
pytest
```

Tests force an in-memory conversation backend so they do not touch `store.db`.

## Project layout

```
database/          SQLite schema + init script
data/              Policy knowledge base (RAG corpus)
scripts/           Entry points (API, MCP, Chroma, CLI, index)
src/agent/         Agentic loop, guardrails, prompts
src/api/           FastAPI app, MCP client, routers
src/auth/          JWT + rate limiting
src/cli/           CLI client
src/db/            SQLite store access layer
src/mcp_server/    FastMCP tools (customer data + policy search)
src/memory/        Conversation memory backends
src/Rag/           Chroma client, embeddings, ingestion, retrieval
src/web/           Static web UI
tests/             pytest suite
```
