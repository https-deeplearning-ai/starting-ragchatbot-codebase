# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

Requires Python 3.13+ and `uv`. On Windows, run the shell scripts from Git Bash, not PowerShell.

```bash
uv sync                                   # install dependencies into .venv
cp .env.example .env                      # then set ANTHROPIC_API_KEY (the .env lives in the repo root)
./run.sh                                  # start the app (same as the line below)
cd backend && uv run uvicorn app:app --reload --port 8000
```

The UI is at `http://localhost:8000` and the API docs at `/docs`.

There is no test suite, linter or formatter configured. `main.py` at the root is an unused stub; the real entry point is `backend/app.py`.

Always go through `uv` for anything Python: the server, one-off scripts (`uv run python ...`), and dependency changes (`uv add <pkg>`, `uv sync`). Never call `pip`, a bare `python`, or the `.venv` interpreter directly.

On this Windows machine, run `unset SSLKEYLOGFILE` before `uv run python ...` (for example to inspect ChromaDB). Otherwise the interpreter aborts with `OPENSSL_Uplink: no OPENSSL_Applink`. `run.sh` already does this and also adds the Norton root certificate to the trust bundle if it is installed.

## Working directory matters

All backend paths are relative to `backend/`, so the server must be started from there (`run.sh` does `cd backend`). `app.py` loads `../docs` and serves `../frontend`, and `config.py` stores ChromaDB in `./chroma_db`, which ends up at `backend/chroma_db/` (gitignored).

## Architecture

FastAPI backend plus a static frontend (`frontend/`, plain JS calling `/api/query`, `/api/courses` and `DELETE /api/sessions/{id}`). It is a RAG system where the LLM triggers retrieval itself through tool use. Retrieval does not run before every answer.

`RAGSystem` (`rag_system.py`) is created at import time of `app.py` and wires everything together. A question follows this path:

1. `app.py` creates a session id if the client sent none, then calls `RAGSystem.query`.
2. `RAGSystem` wraps the question in a prompt, fetches history from `SessionManager`, and calls `AIGenerator.generate_response` with the `search_course_content` tool and `tool_choice: auto`.
3. If `stop_reason == "tool_use"`, `ToolManager` runs `CourseSearchTool`, which calls `VectorStore.search`. A **second** Claude call then runs with the tool result and **without** tools. So a course question costs two API calls and a general question costs one.
4. `RAGSystem` takes the sources recorded in `CourseSearchTool.last_sources`, resets them, and saves the exchange to the session. Each source is `{text, url}` (course and lesson, plus the lesson video link from the catalog metadata, or `None`). The link is kept out of the text Claude sees. `frontend/script.js` renders it as a link opening in a new tab.

Things that span several files:

- **Two-step search** (`vector_store.py`): `course_name` is first resolved to an exact course title by a top-1 vector query on the `course_catalog` collection. That title, plus an optional `lesson_number`, becomes a metadata filter on a top-5 query of `course_content`. The catalog document id is the course title, and `get_existing_course_titles` relies on that for deduplication.
- **Document format** (`document_processor.py`): course files in `docs/` must start with `Course Title:`, `Course Link:` and `Course Instructor:` lines, then `Lesson N: <title>` markers, each optionally followed by a `Lesson Link:` line. Without lesson markers, chunks get no `lesson_number`, so lesson filters never match them.
- **Chunking**: sentence-based, `CHUNK_SIZE` 800 and `CHUNK_OVERLAP` 100. Two behaviors to know about before touching it. First, the overlap loop emits extra smaller chunks at the end of a lesson that sit entirely inside the previous chunk (at least 27 of the 528 stored chunks). Second, the text prefix is inconsistent: only the first chunk of a non-final lesson gets `Lesson N content:`, while every chunk of a course's final lesson gets `Course <title> Lesson N content:`.
- **Ingestion** runs once at startup (`startup_event` in `app.py`), is additive, and skips titles already in the catalog. Every restart still re-parses all files, and edited documents are not re-ingested. To force a rebuild, delete `backend/chroma_db/` or call `add_course_folder(..., clear_existing=True)`.
- **Prompt behavior** lives in `AIGenerator.SYSTEM_PROMPT`: one search per query, and general questions answered without searching. `max_tokens` is 800, and the model name is `ANTHROPIC_MODEL` in `config.py`.
- **Sessions** are an in-memory dict in `SessionManager` with ids like `session_1`, so history is lost on restart. `MAX_HISTORY = 2` means 2 exchanges (4 messages), injected into the system prompt as plain text. The frontend's New Chat button calls `DELETE /api/sessions/{id}`.
- **Adding a tool**: implement the `Tool` ABC in `search_tools.py` and register it in `RAGSystem.__init__`. `ToolManager` exposes its definition to Claude automatically.

All tunables (model name, embedding model `all-MiniLM-L6-v2`, chunk sizes, result count, history length) are in `backend/config.py`. The embedding model is downloaded on first run.

## Known quirks

- `docs/` accepts `.pdf`, `.docx` and `.txt` by extension, but `read_file` opens every file as UTF-8 text, so only `.txt` works in practice.
- `DevStaticFiles` (no-cache headers) is defined in `app.py` but the mount uses plain `StaticFiles`, so it has no effect. Browsers may serve a stale `script.js` after edits.
