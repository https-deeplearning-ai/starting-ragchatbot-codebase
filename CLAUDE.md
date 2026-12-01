# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repository layout

This repo is a course workspace. All application code lives in `starting-ragchatbot-codebase/`, which is itself a separate git checkout (it has its own `.git/`, and the outer repo sees it as untracked). Run git commands for application changes from inside that folder.

`starting-ragchatbot-codebase/` is a RAG chatbot for course materials: a FastAPI backend (`backend/`), a static JS frontend (`frontend/`), ChromaDB for vector storage, and Claude tool use for retrieval. **Read `starting-ragchatbot-codebase/CLAUDE.md` for the commands, architecture and known quirks.** It is the authoritative guide for that code.

## Essentials

- Work from `starting-ragchatbot-codebase/`. It needs Python 3.13+ and `uv`. On Windows, run the shell scripts from Git Bash.
- Install and run: `uv sync`, copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY`, then `./run.sh`. The UI is at `http://localhost:8000`.
- The server must start from `backend/`, because paths such as `../docs`, `../frontend` and `./chroma_db` are relative to it. `run.sh` handles this.
- There is no test suite, linter or formatter configured.
- `starting-ragchatbot-codebase/.venv/` is the project virtualenv (thousands of files). Exclude it from searches and don't edit inside it.
