# RepoHub Enterprise Evaluation Suite (`evals/`)

Repeatable full-stack and AI evaluation harness covering backend tests, frontend builds & contracts, code indexing, hybrid RAG retrieval, AI assistant tool orchestration, security boundaries, GitHub ingestion/webhooks, and deployment configuration.

## Suites

1. **`backend_tests`** — Runs `pytest -v` (48 unit/integration tests) and full Alembic `001 -> 007` upgrade/downgrade round-trip on an isolated temporary SQLite database.
2. **`frontend`** — Runs `npm run build`, checks strict `tsc -b --noEmit`, verifies React API client paths against FastAPI routes, checks WebSocket React Query key invalidation alignment, audits UI wiring, and checks frontend test presence.
3. **`ai_retrieval`** — Evaluates Python AST & TypeScript structural chunking fidelity, sensitive/binary filtering, 50-file tree cap behavior, empty-tree re-index safety, hybrid semantic/lexical retrieval (`Recall@1`, `Recall@3`, `MRR`), bounded file line reconstruction, and embedding dimension compatibility.
4. **`ai_assistant`** — Evaluates tool-routing coverage across intents, execution & `AIToolLog` auditing across all 9 declared tools, multi-turn conversation history retention, `revision` scoping, citation grounding & prompt-injection guardrails, and optional live Gemini grounded chat + PDF generation.
5. **`security`** — Tests cross-tenant IDOR isolation across 9 endpoints, RBAC matrix (`owner`/`admin`/`member`/`viewer`/outsider), path traversal & null-byte payloads, webhook HMAC enforcement & fail-open check, CORS allowlist & 422/500 origin reflection, API key expiry, rate-limiter coverage, and OAuth CSRF state.
6. **`ingestion_webhooks`** — Verifies the webhook push/PR -> metrics refresh -> `repository_updated` WS event -> push indexing pipeline, sync worker partial-failure handling, analytics accuracy, and webhook edge cases.
7. **`infra_config`** — Checks Alembic vs SQLAlchemy `Base.metadata` schema parity, audits Docker/Compose/Nginx/Render/Railway configs, and (with `--live`) probes local SQLite DB (read-only), Redis, and live Gemini APIs.

## Running

```bash
# Offline deterministic evals (safe for CI, no external API calls)
backend/.venv/bin/python evals/run_evals.py

# Include live local DB, Redis, and Gemini API checks
backend/.venv/bin/python evals/run_evals.py --live

# Run specific suites only
backend/.venv/bin/python evals/run_evals.py --suite ai_retrieval,ai_assistant

# Enforce zero regression failures (CI mode)
backend/.venv/bin/python evals/run_evals.py --strict
```

Reports are written to `evals/reports/latest_report.json` and `evals/reports/latest_report.md`.
