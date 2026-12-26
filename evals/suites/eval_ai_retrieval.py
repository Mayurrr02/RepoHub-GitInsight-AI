"""Evaluations for Code Indexing, AST/Regex Chunking, Embeddings, and Hybrid Retrieval."""

from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock, patch

from evals.suites.common import SuiteResult, get_isolated_runtime, timed_case

SUITE_NAME = "ai_retrieval"


def _eval_multilang_chunking_fidelity() -> dict:
    """Evaluate AST & structural regex chunkers for boundary validity and coverage."""
    get_isolated_runtime()
    from app.services.code_indexer import extract_chunks_and_symbols

    py_src = '''"""Auth module."""
import os
from datetime import datetime

TOKEN_TTL = 900

class TokenService:
    """Handles JWT generation."""
    async def issue(self, user_id: int) -> str:
        return f"tok-{user_id}"

def verify_signature(sig: str) -> bool:
    return bool(sig)
'''
    ts_src = '''import React from 'react';
import { api } from './client';

export interface AuthUser {
  id: number;
  login: string;
}

export const formatUser = (u: AuthUser) => u.login;
export const checkAdmin = (u: AuthUser) => u.id === 1;
export function renderBadge(name: string) {
  return name.toUpperCase();
}
'''
    # Include consecutive TypeScript declarations and a 2-regex match case (`export const x = () =>`)
    py_chunks, py_syms = extract_chunks_and_symbols("app/auth.py", py_src)
    ts_chunks, ts_syms = extract_chunks_and_symbols("src/Auth.tsx", ts_src)

    issues: list[str] = []

    for c in py_chunks + ts_chunks:
        if c.start_line > c.end_line or c.start_line < 1:
            issues.append(f"Invalid line span {c.start_line}-{c.end_line} for chunk '{c.name}'")

    # Check if top-level Python imports/constants (lines 2-5) are covered by any chunk
    py_covered = set()
    for c in py_chunks:
        py_covered.update(range(c.start_line, c.end_line + 1))
    if 2 not in py_covered or 5 not in py_covered:
        issues.append("Python AST chunker drops top-level imports (line 2) and module constants (line 5).")

    # Check TS top-level imports (line 1-2)
    ts_covered = set()
    for c in ts_chunks:
        ts_covered.update(range(c.start_line, c.end_line + 1))
    if 1 not in ts_covered:
        issues.append("TypeScript regex chunker drops leading imports (line 1).")

    expected_py_syms = {"TokenService", "TokenService.issue", "verify_signature"}
    got_py_syms = {s.name for s in py_syms}
    expected_ts_syms = {"AuthUser", "formatUser", "checkAdmin", "renderBadge"}
    got_ts_syms = {s.name for s in ts_syms}

    sym_recall = (len(expected_py_syms & got_py_syms) + len(expected_ts_syms & got_ts_syms)) / (
        len(expected_py_syms) + len(expected_ts_syms)
    )

    score = max(0.0, round(sym_recall - 0.15 * len(issues), 2))
    return {
        "status": "pass" if not issues and sym_recall == 1.0 else ("warn" if sym_recall == 1.0 else "fail"),
        "score": score,
        "category": "quality",
        "severity": "medium",
        "metrics": {
            "symbol_recall": round(sym_recall, 3),
            "py_chunks": len(py_chunks),
            "ts_chunks": len(ts_chunks),
            "boundary_or_coverage_issues": len(issues),
        },
        "details": "; ".join(issues) if issues else "All Python AST & TypeScript chunks have valid spans and 100% symbol recall.",
        "evidence": issues or [f"Python symbols={sorted(got_py_syms)}, TS symbols={sorted(got_ts_syms)}"],
    }


def _eval_binary_and_50_file_cap_handling() -> dict:
    """Verify binary content filtering and indexing behavior on large trees."""
    SessionLocal, _ = get_isolated_runtime()
    from app.models import Repository, User
    from app.services.code_indexer import index_repository_revision, should_skip_file

    db = SessionLocal()
    try:
        u = User(github_id=101, login="idx-eval")
        db.add(u)
        db.flush()
        repo = Repository(
            user_id=u.id,
            github_id=10101,
            name="large-repo",
            full_name="idx-eval/large-repo",
            html_url="https://github.com/idx-eval/large-repo",
        )
        db.add(repo)
        db.commit()

        # Tree with 60 files (alphabetically docs/00..54 before src/auth.py) + binary content in a .py file
        tree = [{"type": "blob", "path": f"docs/doc_{i:02d}.md"} for i in range(55)]
        tree.append({"type": "blob", "path": "src/auth.py"})
        tree.append({"type": "blob", "path": "src/binary_blob.py"})

        async def fake_fetch_content(_token, _full_name, path, ref=None):
            if path == "src/binary_blob.py":
                return "ELF\x00\x00\x00binary_payload"
            if path == "src/auth.py":
                return "def authenticate(): return True\n"
            return f"# Doc {path}\nSome markdown text.\n"

        with patch("app.services.code_indexer.fetch_repository_tree", new=AsyncMock(return_value=tree)), \
             patch("app.services.code_indexer.fetch_file_content", new=fake_fetch_content):
            res = asyncio.run(index_repository_revision(db, repo, "tok", target_sha="sha-cap-1"))

        from app.models import CodeChunk

        indexed_paths = {
            r[0] for r in db.query(CodeChunk.file_path).filter(CodeChunk.repository_id == repo.id).distinct().all()
        }
        src_auth_indexed = "src/auth.py" in indexed_paths
        secrets_skipped = all(should_skip_file(p) for p in (".env", ".env.local", "keys/id_rsa", "cert.pem", "node_modules/a.js"))

        issues = []
        if not src_auth_indexed:
            issues.append("50-file naive slice `candidate_files[:50]` skipped `src/auth.py` because `docs/doc_*.md` sorted earlier.")
        if not secrets_skipped:
            issues.append("Secret/vendor path filter missed one or more sensitive patterns.")

        # Also test direct binary file when under 50 limit
        tree_bin = [{"type": "blob", "path": "src/binary_blob.py"}]
        with patch("app.services.code_indexer.fetch_repository_tree", new=AsyncMock(return_value=tree_bin)), \
             patch("app.services.code_indexer.fetch_file_content", new=fake_fetch_content):
            asyncio.run(index_repository_revision(db, repo, "tok", target_sha="sha-bin-1"))
        bin_chunks = db.query(CodeChunk).filter(CodeChunk.commit_sha == "sha-bin-1").count()
        if bin_chunks > 0:
            issues.append("`is_binary()` helper in `code_indexer.py` is never called during indexing; null-byte content was indexed.")

        score = max(0.0, 1.0 - 0.35 * len(issues))
        return {
            "status": "pass" if not issues else "warn",
            "score": round(score, 2),
            "category": "quality",
            "severity": "medium",
            "metrics": {
                "indexed_files": res.get("indexed_files"),
                "src_auth_indexed_when_55_docs": src_auth_indexed,
                "binary_chunks_indexed": bin_chunks,
            },
            "details": "; ".join(issues) if issues else "Code indexer handles large trees and binary filtering cleanly.",
            "evidence": issues,
        }
    finally:
        db.close()


def _eval_empty_tree_reindex_safety() -> dict:
    """Ensure re-indexing on transient empty Git tree does not destroy existing indexed chunks."""
    SessionLocal, _ = get_isolated_runtime()
    from app.models import CodeChunk, Repository, User
    from app.services.code_indexer import index_repository_revision

    db = SessionLocal()
    try:
        u = User(github_id=102, login="empty-tree-user")
        db.add(u)
        db.flush()
        repo = Repository(
            user_id=u.id,
            github_id=10201,
            name="safe-idx",
            full_name="empty-tree-user/safe-idx",
            html_url="https://github.com/empty-tree-user/safe-idx",
        )
        db.add(repo)
        db.flush()
        db.add(
            CodeChunk(
                repository_id=repo.id,
                commit_sha="sha-good",
                file_path="app/main.py",
                start_line=1,
                end_line=3,
                language="python",
                chunk_type="function",
                name="main",
                content_hash="abc",
                content="def main():\n    return 1",
                embedding="[0.1, 0.2]",
            )
        )
        db.commit()

        # Simulate transient GitHub API failure returning empty tree for the same commit_sha
        with patch("app.services.code_indexer.fetch_repository_tree", new=AsyncMock(return_value=[])):
            asyncio.run(index_repository_revision(db, repo, "tok", target_sha="sha-good"))

        remaining = db.query(CodeChunk).filter(CodeChunk.repository_id == repo.id, CodeChunk.commit_sha == "sha-good").count()
        if remaining == 0:
            return {
                "status": "fail",
                "score": 0.0,
                "category": "quality",
                "severity": "high",
                "metrics": {"remaining_chunks_after_empty_tree": remaining},
                "details": "Transient empty `fetch_repository_tree()` response wipes all existing CodeChunk/CodeSymbol rows for that commit_sha before verifying tree availability.",
            }
        return {
            "status": "pass",
            "score": 1.0,
            "category": "quality",
            "severity": "high",
            "metrics": {"remaining_chunks_after_empty_tree": remaining},
            "details": "Existing code index preserved when remote tree fetch returns empty.",
        }
    finally:
        db.close()


def _eval_hybrid_retrieval_benchmark() -> dict:
    """Measure Recall@1, Recall@3, and MRR across a 10-query curated repository corpus."""
    SessionLocal, _ = get_isolated_runtime()
    from app.models import CodeChunk, Repository, User
    from app.services.embeddings import generate_deterministic_embedding
    from app.services.retrieval import search_code_semantic

    corpus = [
        ("backend/app/core/security.py", "decode_token", "function", "def decode_token(token: str, expected_type: str) -> int:\n    payload = jwt.decode(token, settings.jwt_secret_key, algorithms=['HS256'])\n    return int(payload['sub'])"),
        ("backend/app/core/rate_limit.py", "MemoryRateLimiter", "class", "class MemoryRateLimiter:\n    def is_allowed(self, key: str, max_requests: int, window_seconds: int):\n        return True, max_requests - 1, window_seconds"),
        ("backend/app/api/routes/webhooks.py", "verify_github_signature", "function", "def verify_github_signature(payload: bytes, signature_header: str | None, secret: str | None) -> bool:\n    computed = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()\n    return hmac.compare_digest(expected, computed)"),
        ("backend/app/db/session.py", "get_db", "function", "def get_db():\n    db = SessionLocal()\n    try:\n        yield db\n    finally:\n        db.close()"),
        ("backend/app/services/analytics.py", "calculate_repository_metrics", "function", "def calculate_repository_metrics(db, repository):\n    merge_rate = 100 * sum(pr.merged_at is not None for pr in prs) / len(prs)\n    health = activity * 0.35 + maintenance * 0.25"),
        ("frontend/src/lib/useWebSocket.ts", "useWebSocket", "function", "export function useWebSocket() {\n  const ws = new WebSocket(wsUrl);\n  ws.onmessage = (event) => setLastEvent(JSON.parse(event.data));\n}"),
        ("backend/app/services/code_indexer.py", "parse_python_structural", "function", "def parse_python_structural(content: str):\n    tree = ast.parse(content)\n    return chunks, symbols"),
        ("backend/app/core/rbac.py", "require_org_role", "function", "def require_org_role(min_role: str = 'viewer'):\n    if user_level < required_level:\n        raise HTTPException(status_code=403)"),
        ("backend/app/workers/tasks.py", "sync_repositories", "function", "def sync_repositories(job_id: int) -> int:\n    publish_realtime_event(event='sync_progress', data={'progress': 30})"),
        ("backend/app/services/retrieval.py", "check_repository_access", "function", "def check_repository_access(db: Session, repository_id: int, user_id: int):\n    # Enforce strict tenant isolation\n    return repo"),
    ]

    queries = [
        ("JWT token decoding and HS256 verification", "backend/app/core/security.py"),
        ("HMAC sha256 webhook signature validation", "backend/app/api/routes/webhooks.py"),
        ("sliding window rate limiter implementation", "backend/app/core/rate_limit.py"),
        ("organization RBAC permission enforcement", "backend/app/core/rbac.py"),
        ("Python AST function and class chunking", "backend/app/services/code_indexer.py"),
        ("WebSocket live connection hook", "frontend/src/lib/useWebSocket.ts"),
        ("repository health score and merge rate", "backend/app/services/analytics.py"),
        ("tenant isolation repository access check", "backend/app/services/retrieval.py"),
        ("Celery background sync progress events", "backend/app/workers/tasks.py"),
        ("db session", "backend/app/db/session.py"),  # Tests short token 'db' + punctuation/short queries
    ]

    db = SessionLocal()
    try:
        u = User(github_id=103, login="ret-eval")
        db.add(u)
        db.flush()
        repo = Repository(
            user_id=u.id,
            github_id=10301,
            name="bench-repo",
            full_name="ret-eval/bench-repo",
            html_url="https://github.com/ret-eval/bench-repo",
        )
        db.add(repo)
        db.flush()
        for idx, (fp, name, ctype, content) in enumerate(corpus, start=1):
            db.add(
                CodeChunk(
                    repository_id=repo.id,
                    commit_sha="sha-bench-1",
                    file_path=fp,
                    start_line=1,
                    end_line=len(content.splitlines()),
                    language="typescript" if fp.endswith(".ts") else "python",
                    chunk_type=ctype,
                    name=name,
                    content_hash=f"h-{idx}",
                    content=content,
                    embedding=json.dumps(generate_deterministic_embedding(content)),
                )
            )
        db.commit()

        r1 = 0
        r3 = 0
        rr_sum = 0.0
        misses = []
        for q, expected_fp in queries:
            hits = asyncio.run(search_code_semantic(db, repo.id, u.id, q, limit=3))
            fps = [h["file_path"] for h in hits]
            if fps and fps[0] == expected_fp:
                r1 += 1
            if expected_fp in fps:
                r3 += 1
                rr_sum += 1.0 / (fps.index(expected_fp) + 1)
            else:
                misses.append(f"Query '{q}' missed '{expected_fp}' (got {fps})")

        n = len(queries)
        recall_at_1 = round(r1 / n, 3)
        recall_at_3 = round(r3 / n, 3)
        mrr = round(rr_sum / n, 3)
        status = "pass" if recall_at_3 >= 0.9 else ("warn" if recall_at_3 >= 0.7 else "fail")
        return {
            "status": status,
            "score": round((recall_at_1 * 0.4 + recall_at_3 * 0.6), 3),
            "category": "quality",
            "severity": "high",
            "metrics": {
                "queries": n,
                "recall_at_1": recall_at_1,
                "recall_at_3": recall_at_3,
                "mrr": mrr,
            },
            "details": f"Hybrid retrieval (offline pseudo-embedding + lexical): Recall@1={recall_at_1}, Recall@3={recall_at_3}, MRR={mrr}.",
            "evidence": misses or ["All 10 benchmark retrieval queries matched expected files within top-3."],
        }
    finally:
        db.close()


def _eval_file_reconstruction_fidelity() -> dict:
    """Verify `get_file_content_bounded` reconstructs top-level imports and module lines."""
    SessionLocal, _ = get_isolated_runtime()
    from app.models import CodeChunk, Repository, RepositorySyncCursor, User
    from app.services.code_indexer import extract_chunks_and_symbols
    from app.services.retrieval import get_file_content_bounded

    py_src = """import os
import json

API_VERSION = "v1"

def greet(name: str) -> str:
    return f"hi {name}"
"""
    db = SessionLocal()
    try:
        u = User(github_id=104, login="recon-user")
        db.add(u)
        db.flush()
        repo = Repository(
            user_id=u.id,
            github_id=10401,
            name="recon-repo",
            full_name="recon-user/recon-repo",
            html_url="https://github.com/recon-user/recon-repo",
        )
        db.add(repo)
        db.flush()
        db.add(RepositorySyncCursor(repository_id=repo.id, indexed_commit_sha="sha-r1", indexing_status="completed"))

        chunks, _ = extract_chunks_and_symbols("app/hello.py", py_src)
        for idx, c in enumerate(chunks):
            db.add(
                CodeChunk(
                    repository_id=repo.id,
                    commit_sha="sha-r1",
                    file_path="app/hello.py",
                    start_line=c.start_line,
                    end_line=c.end_line,
                    language="python",
                    chunk_type=c.chunk_type,
                    name=c.name,
                    content_hash=f"rc-{idx}",
                    content=c.content,
                )
            )
        db.commit()

        res = get_file_content_bounded(db, repo.id, u.id, "app/hello.py", start_line=1, end_line=7)
        content = res.get("content", "")
        has_imports = "import os" in content and "API_VERSION" in content
        has_func = "def greet" in content

        if has_imports and has_func:
            return {
                "status": "pass",
                "score": 1.0,
                "category": "quality",
                "severity": "medium",
                "details": "Bounded file retrieval reconstructed both module-level declarations and functions.",
            }
        return {
            "status": "fail",
            "score": 0.5 if has_func else 0.0,
            "category": "quality",
            "severity": "medium",
            "metrics": {"has_imports": has_imports, "has_func": has_func},
            "details": "`get_file_content_bounded` reconstructs files only from stored AST chunks, leaving lines 1-5 (`import os`, `API_VERSION`) blank.",
            "evidence": content.splitlines(),
        }
    finally:
        db.close()


def _eval_embedding_dimension_mismatch_guard() -> dict:
    """Detect silent cosine_similarity=0.0 when stored 3072-d Gemini vectors meet 64-d fallback."""
    get_isolated_runtime()
    from app.services.embeddings import cosine_similarity, generate_deterministic_embedding

    fallback_vec = generate_deterministic_embedding("def auth(): pass")  # 64-d
    gemini_like_vec = [0.02] * 3072  # gemini-embedding-001 produces 3072-d
    sim = cosine_similarity(fallback_vec, gemini_like_vec)
    if sim == 0.0:
        return {
            "status": "warn",
            "score": 0.5,
            "category": "quality",
            "severity": "high",
            "metrics": {"fallback_dim": len(fallback_vec), "live_gemini_dim": len(gemini_like_vec), "similarity": sim},
            "details": (
                f"Embedding dimension mismatch: offline fallback generates {len(fallback_vec)}-d vectors while live "
                f"`gemini-embedding-001` generates {len(gemini_like_vec)}-d vectors, and `CodeChunk.embedding` caches by "
                "content_hash without storing provider/dimension; mixed environments silently yield cosine_similarity=0.0."
            ),
        }
    return {"status": "pass", "score": 1.0, "details": "Embedding dimensions are aligned."}


def run_suite() -> SuiteResult:
    """Execute all code indexing, embedding, and retrieval evals."""
    t0 = time.perf_counter()
    cases = [
        timed_case("IDX-01", SUITE_NAME, "Python AST & TypeScript regex chunking fidelity", _eval_multilang_chunking_fidelity, severity="medium", category="quality"),
        timed_case("IDX-02", SUITE_NAME, "Secret/binary filtering & 50-file tree cap behavior", _eval_binary_and_50_file_cap_handling, severity="medium", category="quality"),
        timed_case("IDX-03", SUITE_NAME, "Empty-tree destructive re-indexing guard", _eval_empty_tree_reindex_safety, severity="high", category="quality"),
        timed_case("RET-01", SUITE_NAME, "Hybrid semantic + lexical retrieval benchmark (Recall@1/3, MRR)", _eval_hybrid_retrieval_benchmark, severity="high", category="quality"),
        timed_case("RET-02", SUITE_NAME, "Bounded file line reconstruction fidelity", _eval_file_reconstruction_fidelity, severity="medium", category="quality"),
        timed_case("RET-03", SUITE_NAME, "Offline vs live embedding dimension compatibility", _eval_embedding_dimension_mismatch_guard, severity="high", category="quality"),
    ]
    return SuiteResult(
        suite=SUITE_NAME,
        description="Code indexing, AST/regex structural parsing, embeddings, and hybrid retrieval quality",
        cases=cases,
        duration_ms=(time.perf_counter() - t0) * 1000,
    )
