# RepoHub Enterprise — Project Evaluation Report

- **Generated (UTC)**: `2026-12-18T05:54:41.688140+00:00`
- **Mode**: `Offline + Live Services`
- **Overall Project Score**: **60.9%** (13 pass, 9 warn, 10 fail, 0 skip)
- **Regression Gate**: `PASS`

## Suite Scorecard

| Suite | Score | Pass | Warn | Fail | Skip | Duration |
|---|---:|---:|---:|---:|---:|---:|
| `backend_tests` | 100.0% | 2 | 0 | 0 | 0 | 7824ms |
| `frontend` | 40.0% | 2 | 1 | 3 | 0 | 5266ms |
| `ai_retrieval` | 49.3% | 1 | 3 | 2 | 0 | 559ms |
| `ai_assistant` | 62.7% | 1 | 2 | 2 | 0 | 73583ms |
| `security` | 66.7% | 3 | 1 | 2 | 0 | 525ms |
| `ingestion_webhooks` | 100.0% | 4 | 0 | 0 | 0 | 332ms |
| `infra_config` | 33.3% | 0 | 2 | 1 | 0 | 17115ms |

## Detailed Findings & Metrics

### backend_tests — 100.0%
_Existing backend test suite execution and database migration reversibility_

| ID | Title | Status | Severity | Score | Details |
|---|---|---|---|---:|---|
| `BT-01` | Backend pytest unit & integration suite | **PASS** | critical | 1.00 | Pytest executed 48 tests: 48 passed, 0 failed, 2 warnings. |
| `BT-02` | Alembic 001->007 full upgrade/downgrade cycle | **PASS** | high | 1.00 | All 7 Alembic revisions upgraded cleanly to head, downgraded -1, re-upgraded, and rolled back to base. |

### frontend — 40.0%
_Frontend TypeScript compilation, API/WebSocket contract alignment, UI wiring, and test coverage_

| ID | Title | Status | Severity | Score | Details |
|---|---|---|---|---:|---|
| `FE-01` | Vite + tsc production bundle build | **PASS** | critical | 1.00 | Vite + `tsc -b` production build succeeded (JS bundle 475.08 kB). |
| `FE-02` | Strict `tsc -b --noEmit` & clean config check | **FAIL** | medium | 0.00 | `npx tsc -b --noEmit` fails with TS6310 because `tsconfig.node.json` lacks `noEmit` / project ref emit alignment, and `tsc -b` writes compiled `vite.config.js` / `vite.config.d.ts` into `frontend/`. |
| `FE-03` | Frontend API client vs FastAPI OpenAPI route parity | **PASS** | high | 1.00 | 33/33 frontend API calls match registered FastAPI routes. |
| `FE-04` | WebSocket `repository_updated` React Query key alignment | **FAIL** | high | 0.15 | RealtimeSyncToast `repository_updated` invalidates unused keys ['repository', 'repository-intelligence'] while missing active page query keys ['repository-detail', 'productivity', 'bottlenecks', 'user-profile'] (e.g., RepositoriesPage uses `repository-detail`). |
| `FE-05` | Frontend route, status badge & filter wiring | **WARN** | medium | 0.25 | Sidebar `GitHub Connection` badge renders static `Live` instead of real WebSocket/GitHub connection state.; ActivityPage filter state (`all\|commits\|prs\|issues`) updates buttons only and does not filter rendered events.; LiveNotificationBell only handles `sync_completed` and ignores `repository_updated` / `sync_failed` / backend Notification records. |
| `FE-06` | Frontend automated test coverage presence | **FAIL** | medium | 0.00 | Zero frontend unit/component/E2E test files (`*.test.*` / `*.spec.*`) and no `test` script in package.json. |

#### Actionable Evidence
- **`FE-02` (Strict `tsc -b --noEmit` & clean config check)**: `npx tsc -b --noEmit` fails with TS6310 because `tsconfig.node.json` lacks `noEmit` / project ref emit alignment, and `tsc -b` writes compiled `vite.config.js` / `vite.config.d.ts` into `frontend/`.
  - Metrics: `{"returncode": 1, "stray_emitted_files": ["vite.config.js", "vite.config.d.ts"]}`
  - tsconfig.json(1,361): error TS6310: Referenced project '/Users/apple/Documents/ALL/Codex/2026-08-04/phase-1-foundation-github-integration-mvp/frontend/tsconfig.node.json' may not disable emit.
  - Stray emitted files: ['vite.config.js', 'vite.config.d.ts']
- **`FE-04` (WebSocket `repository_updated` React Query key alignment)**: RealtimeSyncToast `repository_updated` invalidates unused keys ['repository', 'repository-intelligence'] while missing active page query keys ['repository-detail', 'productivity', 'bottlenecks', 'user-profile'] (e.g., RepositoriesPage uses `repository-detail`).
  - Metrics: `{"invalidated_keys": ["repositories", "repo-metrics", "developer", "history", "team-overview", "rankings", "repository", "repository-intelligence"], "orphaned_keys": ["repository", "repository-intelligence"], "missing_active_keys": ["repository-detail", "productivity", "bottlenecks", "user-profile"]}`
  - Active page keys: ['api-keys', 'audit-logs', 'bottlenecks', 'conversations', 'developer', 'history', 'me', 'org-members', 'org-repos', 'organization', 'organizations', 'productivity', 'rankings', 'repo-metrics', 'repositories', 'repository-detail', 'team-overview', 'user-profile', 'user-repos']
  - Orphaned invalidations: ['repository', 'repository-intelligence']
- **`FE-05` (Frontend route, status badge & filter wiring)**: Sidebar `GitHub Connection` badge renders static `Live` instead of real WebSocket/GitHub connection state.; ActivityPage filter state (`all|commits|prs|issues`) updates buttons only and does not filter rendered events.; LiveNotificationBell only handles `sync_completed` and ignores `repository_updated` / `sync_failed` / backend Notification records.
  - Metrics: `{"ux_wiring_gaps": 3}`
  - Sidebar `GitHub Connection` badge renders static `Live` instead of real WebSocket/GitHub connection state.
  - ActivityPage filter state (`all|commits|prs|issues`) updates buttons only and does not filter rendered events.
  - LiveNotificationBell only handles `sync_completed` and ignores `repository_updated` / `sync_failed` / backend Notification records.
- **`FE-06` (Frontend automated test coverage presence)**: Zero frontend unit/component/E2E test files (`*.test.*` / `*.spec.*`) and no `test` script in package.json.
  - Metrics: `{"frontend_test_files": 0, "has_test_script": false}`

### ai_retrieval — 49.3%
_Code indexing, AST/regex structural parsing, embeddings, and hybrid retrieval quality_

| ID | Title | Status | Severity | Score | Details |
|---|---|---|---|---:|---|
| `IDX-01` | Python AST & TypeScript regex chunking fidelity | **WARN** | medium | 0.70 | Python AST chunker drops top-level imports (line 2) and module constants (line 5).; TypeScript regex chunker drops leading imports (line 1). |
| `IDX-02` | Secret/binary filtering & 50-file tree cap behavior | **WARN** | medium | 0.30 | 50-file naive slice `candidate_files[:50]` skipped `src/auth.py` because `docs/doc_*.md` sorted earlier.; `is_binary()` helper in `code_indexer.py` is never called during indexing; null-byte content was indexed. |
| `IDX-03` | Empty-tree destructive re-indexing guard | **FAIL** | high | 0.00 | Transient empty `fetch_repository_tree()` response wipes all existing CodeChunk/CodeSymbol rows for that commit_sha before verifying tree availability. |
| `RET-01` | Hybrid semantic + lexical retrieval benchmark (Recall@1/3, MRR) | **PASS** | high | 0.96 | Hybrid retrieval (offline pseudo-embedding + lexical): Recall@1=0.9, Recall@3=1.0, MRR=0.95. |
| `RET-02` | Bounded file line reconstruction fidelity | **FAIL** | medium | 0.50 | `get_file_content_bounded` reconstructs files only from stored AST chunks, leaving lines 1-5 (`import os`, `API_VERSION`) blank. |
| `RET-03` | Offline vs live embedding dimension compatibility | **WARN** | high | 0.50 | Embedding dimension mismatch: offline fallback generates 64-d vectors while live `gemini-embedding-001` generates 3072-d vectors, and `CodeChunk.embedding` caches by content_hash without storing provider/dimension; mixed environments silently yield cosine_similarity=0.0. |

#### Actionable Evidence
- **`IDX-01` (Python AST & TypeScript regex chunking fidelity)**: Python AST chunker drops top-level imports (line 2) and module constants (line 5).; TypeScript regex chunker drops leading imports (line 1).
  - Metrics: `{"symbol_recall": 1.0, "py_chunks": 4, "ts_chunks": 4, "boundary_or_coverage_issues": 2}`
  - Python AST chunker drops top-level imports (line 2) and module constants (line 5).
  - TypeScript regex chunker drops leading imports (line 1).
- **`IDX-02` (Secret/binary filtering & 50-file tree cap behavior)**: 50-file naive slice `candidate_files[:50]` skipped `src/auth.py` because `docs/doc_*.md` sorted earlier.; `is_binary()` helper in `code_indexer.py` is never called during indexing; null-byte content was indexed.
  - Metrics: `{"indexed_files": 50, "src_auth_indexed_when_55_docs": false, "binary_chunks_indexed": 1}`
  - 50-file naive slice `candidate_files[:50]` skipped `src/auth.py` because `docs/doc_*.md` sorted earlier.
  - `is_binary()` helper in `code_indexer.py` is never called during indexing; null-byte content was indexed.
- **`IDX-03` (Empty-tree destructive re-indexing guard)**: Transient empty `fetch_repository_tree()` response wipes all existing CodeChunk/CodeSymbol rows for that commit_sha before verifying tree availability.
  - Metrics: `{"remaining_chunks_after_empty_tree": 0}`
- **`RET-02` (Bounded file line reconstruction fidelity)**: `get_file_content_bounded` reconstructs files only from stored AST chunks, leaving lines 1-5 (`import os`, `API_VERSION`) blank.
  - Metrics: `{"has_imports": false, "has_func": true}`
  -    1 | 
  -    2 | 
  -    3 | 
  -    4 | 
  -    5 | 
- **`RET-03` (Offline vs live embedding dimension compatibility)**: Embedding dimension mismatch: offline fallback generates 64-d vectors while live `gemini-embedding-001` generates 3072-d vectors, and `CodeChunk.embedding` caches by content_hash without storing provider/dimension; mixed environments silently yield cosine_similarity=0.0.
  - Metrics: `{"fallback_dim": 64, "live_gemini_dim": 3072, "similarity": 0.0}`

### ai_assistant — 62.7%
_AI Repository Assistant tool routing, grounding, conversation memory, safety, and live LLM checks_

| ID | Title | Status | Severity | Score | Details |
|---|---|---|---|---:|---|
| `AI-01` | Tool routing coverage & unreachable tool detection | **FAIL** | high | 0.71 | Heuristic router matched 5/7 intents. Unreachable declared tools (never invoked by orchestrator): ['get_file_content', 'get_related_symbols']. |
| `AI-02` | 9-tool registry execution, citations & AIToolLog audit | **PASS** | critical | 1.00 | 9/9 AI tools executed cleanly, emitting 8 citations and 9 AIToolLog rows. |
| `AI-03` | Multi-turn conversation memory & revision scoping | **FAIL** | high | 0.00 | Follow-up turn in same conversation_id does NOT include prior AIMessage history in LLM prompt.; `revision='rev-old-001'` passed to chat_with_repository_assistant is ignored; search_code scanned all revisions instead of scoping to `rev-old-001`. |
| `AI-04` | Citation validity & prompt injection guardrails | **WARN** | medium | 0.67 | SYSTEM_PROMPT lacks explicit prompt-injection defense instructing the model to treat repo code/commits as untrusted data. |
| `AI-05` | Live Gemini end-to-end grounded chat & PDF report | **WARN** | high | 0.75 | Live AI chat responded in 39548.5ms (model=gemini-3.5-flash), cited `app/auth.py`=True, PDF generated=True. High latency due to primary model 504 timeout before fallback! |

#### Actionable Evidence
- **`AI-01` (Tool routing coverage & unreachable tool detection)**: Heuristic router matched 5/7 intents. Unreachable declared tools (never invoked by orchestrator): ['get_file_content', 'get_related_symbols'].
  - Metrics: `{"intents_tested": 7, "intents_matched": 5, "routing_accuracy": 0.714, "unreachable_declared_tools": ["get_file_content", "get_related_symbols"]}`
  - Prompt 'Show lines 1 to 20 of file app/auth.py...' expected ['get_file_content'] but selected ['search_code']
  - Prompt 'Find symbol definitions related to verify_...' expected ['get_related_symbols'] but selected ['search_code']
  - Declared tools (9): ['get_commit_details', 'get_commit_history', 'get_contributors', 'get_file_content', 'get_issue', 'get_pull_request', 'get_related_symbols', 'get_repository_overview', 'search_code']
- **`AI-03` (Multi-turn conversation memory & revision scoping)**: Follow-up turn in same conversation_id does NOT include prior AIMessage history in LLM prompt.; `revision='rev-old-001'` passed to chat_with_repository_assistant is ignored; search_code scanned all revisions instead of scoping to `rev-old-001`.
  - Metrics: `{"conversation_id": 1, "multiturn_history_injected": false, "revision_scoping_honored": false}`
  - Follow-up turn in same conversation_id does NOT include prior AIMessage history in LLM prompt.
  - `revision='rev-old-001'` passed to chat_with_repository_assistant is ignored; search_code scanned all revisions instead of scoping to `rev-old-001`.
- **`AI-04` (Citation validity & prompt injection guardrails)**: SYSTEM_PROMPT lacks explicit prompt-injection defense instructing the model to treat repo code/commits as untrusted data.
  - Metrics: `{"citations_count": 3, "invalid_citations": 0, "system_prompt_injection_guard": false}`
  - SYSTEM_PROMPT lacks explicit prompt-injection defense instructing the model to treat repo code/commits as untrusted data.
- **`AI-05` (Live Gemini end-to-end grounded chat & PDF report)**: Live AI chat responded in 39548.5ms (model=gemini-3.5-flash), cited `app/auth.py`=True, PDF generated=True. High latency due to primary model 504 timeout before fallback!
  - Metrics: `{"configured_model": "gemini-3.5-flash", "chat_latency_ms": 39548.5, "report_latency_ms": 33028.0, "cites_file": true, "mentions_hs256_or_symbol": true, "pdf_ok": true}`
  - Based on the indexed repository evidence for `live-eval-user/eval-service` (ID: 1), here is the analysis regarding how authentication verifies tokens in `app/auth.py`.

### A. Verified Facts
* **File Path:** `app/auth.py`
* **Commit SHA:** 

### security — 66.7%
_Multi-tenant isolation, RBAC, path traversal, webhook auth, CORS, and OAuth/rate-limiting_

| ID | Title | Status | Severity | Score | Details |
|---|---|---|---|---:|---|
| `SEC-01` | Cross-tenant repository, AI & report IDOR isolation | **PASS** | critical | 1.00 | 9/9 cross-tenant access attempts properly blocked. |
| `SEC-02` | Organization RBAC matrix (owner/admin/member/viewer) | **PASS** | critical | 1.00 | 7/7 RBAC matrix checks enforced accurately. |
| `SEC-03` | Path traversal & null-byte injection resistance | **PASS** | high | 1.00 | 5/5 path traversal payloads blocked. |
| `SEC-04` | Webhook HMAC enforcement & fail-open behavior check | **FAIL** | critical | 0.50 | HMAC verification works when GITHUB_WEBHOOK_SECRET is configured, BUT `verify_github_signature()` fails OPEN (accepts unsigned forged webhooks with 202) whenever GITHUB_WEBHOOK_SECRET is unset/empty. |
| `SEC-05` | CORS allowlist & 422/500 origin reflection audit | **FAIL** | high | 0.00 | `main.py` 422/500 exception handlers reflect arbitrary `Origin` with `Access-Control-Allow-Credentials: true`, bypassing CORS allowlist.; `main.py` `allow_origin_regex` allows ANY third-party `*.vercel.app` / `*.railway.app` / `*.onrender.com` origin with credentials. |
| `SEC-06` | API key expiry, rate-limit coverage & OAuth state | **WARN** | medium | 0.50 | `rate_limit()` dependency is only attached in ['organizations.py']; missing on `/ai/chat`, `/ai/report`, `/auth/*`, `/repositories/sync`, `/webhooks/github`.; GitHub OAuth login/callback lacks cryptographic anti-CSRF `state` parameter validation and passes tokens in redirect URL query string. |

#### Actionable Evidence
- **`SEC-04` (Webhook HMAC enforcement & fail-open behavior check)**: HMAC verification works when GITHUB_WEBHOOK_SECRET is configured, BUT `verify_github_signature()` fails OPEN (accepts unsigned forged webhooks with 202) whenever GITHUB_WEBHOOK_SECRET is unset/empty.
  - Metrics: `{"hmac_enforced_when_secret_set": true, "fail_open_when_secret_unset": true}`
- **`SEC-05` (CORS allowlist & 422/500 origin reflection audit)**: `main.py` 422/500 exception handlers reflect arbitrary `Origin` with `Access-Control-Allow-Credentials: true`, bypassing CORS allowlist.; `main.py` `allow_origin_regex` allows ANY third-party `*.vercel.app` / `*.railway.app` / `*.onrender.com` origin with credentials.
  - Metrics: `{"error_handler_reflects_evil_origin": true, "wildcard_paas_origins_allowed": true}`
  - `main.py` 422/500 exception handlers reflect arbitrary `Origin` with `Access-Control-Allow-Credentials: true`, bypassing CORS allowlist.
  - `main.py` `allow_origin_regex` allows ANY third-party `*.vercel.app` / `*.railway.app` / `*.onrender.com` origin with credentials.
- **`SEC-06` (API key expiry, rate-limit coverage & OAuth state)**: `rate_limit()` dependency is only attached in ['organizations.py']; missing on `/ai/chat`, `/ai/report`, `/auth/*`, `/repositories/sync`, `/webhooks/github`.; GitHub OAuth login/callback lacks cryptographic anti-CSRF `state` parameter validation and passes tokens in redirect URL query string.
  - Metrics: `{"expired_api_key_rejected": true, "rate_limited_route_files": ["organizations.py"], "oauth_csrf_state_present": false}`
  - `rate_limit()` dependency is only attached in ['organizations.py']; missing on `/ai/chat`, `/ai/report`, `/auth/*`, `/repositories/sync`, `/webhooks/github`.
  - GitHub OAuth login/callback lacks cryptographic anti-CSRF `state` parameter validation and passes tokens in redirect URL query string.

### ingestion_webhooks — 100.0%
_GitHub ingestion, webhook refresh workflow, Celery/thread fallback, and analytics computations_

| ID | Title | Status | Severity | Score | Details |
|---|---|---|---|---:|---|
| `ING-01` | Uncommitted webhook -> analytics -> WS -> reindex flow | **PASS** | critical | 1.00 | Webhook push + PR flow processed idempotently, refreshed metrics, emitted `repository_updated` WS events, and queued push re-indexing. |
| `ING-02` | Sync worker partial failure isolation & job status | **PASS** | high | 1.00 | Sync worker isolated single-repo failure, persisted healthy repo, and recorded `partial` job status + notification. |
| `ING-03` | Analytics, churn, PR turnaround & team bottlenecks | **PASS** | high | 1.00 | 7/7 repository, developer, and team analytics assertions passed accurately. |
| `ING-04` | Webhook deleted-branch & PR/issue filtering edge cases | **PASS** | medium | 1.00 | Webhook handler safely ignores deleted-branch zero SHAs and filters PR payloads from issues. |

### infra_config — 33.3%
_Schema parity, container/cloud deployment configs, and live environment checks_

| ID | Title | Status | Severity | Score | Details |
|---|---|---|---|---:|---|
| `INF-01` | Alembic vs SQLAlchemy model metadata parity | **WARN** | medium | 0.20 | Detected 23 schema/index differences between Alembic migrations and SQLAlchemy models (including missing indexes like ix_commits_author_login, ix_ai_reports_repository_id, and nullable timestamp drift). |
| `INF-02` | Docker, Compose, Nginx, Render & Railway config audit | **FAIL** | high | 0.20 | docker-compose.prod.yml builds frontend/Dockerfile which runs `npm run dev` (Vite dev server) instead of a built static/nginx bundle.; render.yaml does not declare GITHUB_WEBHOOK_SECRET environment variable.; docker-compose.prod.yml does not pass GITHUB_WEBHOOK_SECRET to backend.; Default GEMINI_MODEL is `gemini-3.5-flash` across config/render/compose, which exceeded 15s-20s timeout in live API probe while `gemini-3.5-flash-lite` responded in <1s. |
| `INF-03` | Live local DB, Redis & Gemini connectivity probe | **WARN** | medium | 0.60 | Live env check: DB tables=33, Redis=down, Gemini embed=ok, Gemini text=ok, Webhook secret=unset. |

#### Actionable Evidence
- **`INF-01` (Alembic vs SQLAlchemy model metadata parity)**: Detected 23 schema/index differences between Alembic migrations and SQLAlchemy models (including missing indexes like ix_commits_author_login, ix_ai_reports_repository_id, and nullable timestamp drift).
  - Metrics: `{"total_diffs": 23, "add_index_diffs": 9, "nullability_diffs": 5}`
  - [('modify_nullable', None, 'ai_reports', 'created_at', {'existing_type': DATETIME(), 'existing_server_default': DefaultClause(<sqlalchemy.sq
  - ('add_index', Index('ix_ai_reports_repository_id', Column('repository_id', Integer(), table=<ai_reports>)))
  - ('remove_index', Index('ix_audit_logs_org_id', Column('organization_id', INTEGER(), table=<audit_logs>)))
  - ('add_index', Index('ix_audit_logs_organization_id', Column('organization_id', Integer(), table=<audit_logs>)))
  - ('add_index', Index('ix_commits_author_login', Column('author_login', String(length=255), table=<commits>)))
- **`INF-02` (Docker, Compose, Nginx, Render & Railway config audit)**: docker-compose.prod.yml builds frontend/Dockerfile which runs `npm run dev` (Vite dev server) instead of a built static/nginx bundle.; render.yaml does not declare GITHUB_WEBHOOK_SECRET environment variable.; docker-compose.prod.yml does not pass GITHUB_WEBHOOK_SECRET to backend.; Default GEMINI_MODEL is `gemini-3.5-flash` across config/render/compose, which exceeded 15s-20s timeout in live API probe while `gemini-3.5-flash-lite` responded in <1s.
  - Metrics: `{"config_issues": 4}`
  - docker-compose.prod.yml builds frontend/Dockerfile which runs `npm run dev` (Vite dev server) instead of a built static/nginx bundle.
  - render.yaml does not declare GITHUB_WEBHOOK_SECRET environment variable.
  - docker-compose.prod.yml does not pass GITHUB_WEBHOOK_SECRET to backend.
  - Default GEMINI_MODEL is `gemini-3.5-flash` across config/render/compose, which exceeded 15s-20s timeout in live API probe while `gemini-3.5-flash-lite` responded in <1s.
- **`INF-03` (Live local DB, Redis & Gemini connectivity probe)**: Live env check: DB tables=33, Redis=down, Gemini embed=ok, Gemini text=ok, Webhook secret=unset.
  - Metrics: `{"db_dialect": "sqlite", "gemini_key_configured": true, "gemini_model": "gemini-3.5-flash", "github_oauth_configured": true, "webhook_secret_configured": false, "jwt_secret_is_default": false, "db_tables_count": 33, "db_non_empty_tables": {}, "redis_reachable": false, "gemini_embedding_dim": 3072, "gemini_gemini-3.5-flash-lite_ms": 721.9, "gemini_embed_ok": true, "gemini_text_ok": true}`
  - SQLite repo_hub.db has 33 tables; populated domain tables: none (empty DB).
  - Redis unreachable (ConnectionError): app falls back to in-memory WS & thread sync.
  - Gemini embedding `gemini-embedding-001`: OK (dim=3072).
  - Gemini text `gemini-3.5-flash` failed: ServerError: 504 DEADLINE_EXCEEDED. {'error': {'code': 504, 'message': 'Deadline expired before operation could complete.', 'status':
  - Gemini text `gemini-3.5-flash-lite`: OK (721.9ms)
