# AGENTS.md — Orca Multi-Agent Collaboration Guide

This repository is developed in **Orca** using parallel git worktrees across **Antigravity (`agy`)** and **Grok / Cursor CLI (`agent` / `grok`)**.

## Stack & Conventions
- Python 3.12+, `fastmcp`, `httpx`, `pydantic`, built-in `sqlite3`, `pytest` + `pytest-asyncio`.
- Keep modules small, typed, and easy to test with mocked HTTP responses (no live Garmin credentials required in unit tests).
- Never commit `.env`, API keys, SQLite databases, or `garmin_cn_tokens.json`.
- Read `SPEC.md` before writing code so all worktrees stay aligned on `models.py` and `GarminProvider`.

## Recommended Worktree Split (Avoid Merge Conflicts)
When running parallel agents in Orca, assign non-overlapping files:

### Worktree A — Core Architecture & Official Personal API (e.g., Antigravity)
- Owns: `pyproject.toml`, `src/garmin_mcp/config.py`, `src/garmin_mcp/models.py`, `src/garmin_mcp/providers/base.py`, `src/garmin_mcp/providers/personal_api.py`, `tests/test_personal_api.py`.
- Deliverable: Working token exchange (`ApiKey` -> short-lived Bearer token with 60s pre-expiry refresh & 401 retry) and official Personal API read methods.

### Worktree B — SQLite Cache, China Adapter & Normalizer (e.g., Grok / Cursor CLI)
- Owns: `src/garmin_mcp/cache.py`, `src/garmin_mcp/providers/china_api.py`, `src/garmin_mcp/normalizer.py`, `tests/test_cache.py`, `tests/test_normalizer.py`.
- Deliverable: SQLite cache (today TTL 10m, past dates permanent), `garminconnect>=0.3` (`is_cn=True`) adapter with semantic error messages, and UTC+8 compact normalizer.

### Worktree C — MCP Server & Integration (Merge after A + B)
- Owns: `src/garmin_mcp/server.py`, `README.md`.
- Deliverable: FastMCP server exposing the 6 intent-based tools over `stdio` (default) and `streamable-http` (with Bearer auth middleware).

## Verification Before Finishing a Worktree
- Run `pytest` and ensure all unit tests pass without network access.
- Verify no secrets or raw token dumps appear in logs or tool outputs.
