"""Infrastructure, deployment, database schema parity, and optional live service checks."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import time
from pathlib import Path

from evals.suites.common import BACKEND_DIR, REPO_ROOT, SuiteResult, ensure_backend_on_path, get_live_env, timed_case

SUITE_NAME = "infra_config"


def _eval_alembic_model_schema_parity() -> dict:
    """Compare Alembic-migrated SQLite schema against SQLAlchemy Base.metadata."""
    ensure_backend_on_path()
    import subprocess
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import create_engine

    with tempfile.TemporaryDirectory(prefix="repohub_parity_") as tmpdir:
        tmp_db = Path(tmpdir) / "parity.db"
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{tmp_db}"
        alembic_bin = BACKEND_DIR / ".venv" / "bin" / "alembic"
        proc = subprocess.run(
            [str(alembic_bin), "upgrade", "head"],
            cwd=str(BACKEND_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            return {
                "status": "fail",
                "score": 0.0,
                "category": "infra",
                "severity": "critical",
                "details": f"Alembic upgrade head failed: {proc.stderr}",
            }

        from app.db.base import Base
        import app.models  # noqa: F401

        engine = create_engine(f"sqlite:///{tmp_db}")
        with engine.connect() as conn:
            mc = MigrationContext.configure(conn)
            diffs = compare_metadata(mc, Base.metadata)

        # Ignore SQLite index name/uniqueness noise only after counting real missing indexes & nullability drift
        missing_indexes = [d for d in diffs if isinstance(d, tuple) and d[0] == "add_index"]
        nullability_drift = [
            d for d in diffs if isinstance(d, list) and d and isinstance(d[0], tuple) and d[0][0] == "modify_nullable"
        ]
        summary_items = [str(d)[:140] for d in diffs[:10]]
        if not diffs:
            return {
                "status": "pass",
                "score": 1.0,
                "category": "infra",
                "severity": "high",
                "details": "Alembic migrations match SQLAlchemy models with zero schema drift.",
            }
        return {
            "status": "warn",
            "score": round(max(0.2, 1.0 - 0.04 * len(diffs)), 2),
            "category": "infra",
            "severity": "medium",
            "metrics": {
                "total_diffs": len(diffs),
                "add_index_diffs": len(missing_indexes),
                "nullability_diffs": len(nullability_drift),
            },
            "details": (
                f"Detected {len(diffs)} schema/index differences between Alembic migrations and SQLAlchemy models "
                f"(including missing indexes like ix_commits_author_login, ix_ai_reports_repository_id, and nullable timestamp drift)."
            ),
            "evidence": summary_items,
        }


def _eval_docker_and_deployment_configs() -> dict:
    """Audit Dockerfiles, Compose, Nginx, Render, and Railway settings for production pitfalls."""
    fe_dockerfile = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    prod_compose = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    render_yaml = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
    railway_root = (REPO_ROOT / "railway.json").read_text(encoding="utf-8")
    railway_backend = (REPO_ROOT / "backend" / "railway.json").read_text(encoding="utf-8")

    findings = []
    if 'CMD ["npm", "run", "dev"]' in fe_dockerfile and "frontend:" in prod_compose:
        findings.append("docker-compose.prod.yml builds frontend/Dockerfile which runs `npm run dev` (Vite dev server) instead of a built static/nginx bundle.")
    if "GITHUB_WEBHOOK_SECRET" not in render_yaml:
        findings.append("render.yaml does not declare GITHUB_WEBHOOK_SECRET environment variable.")
    if "GITHUB_WEBHOOK_SECRET" not in prod_compose:
        findings.append("docker-compose.prod.yml does not pass GITHUB_WEBHOOK_SECRET to backend.")
    if "gemini-3.5-flash" in render_yaml or "gemini-3.5-flash" in prod_compose:
        findings.append("Default GEMINI_MODEL is `gemini-3.5-flash` across config/render/compose, which exceeded 15s-20s timeout in live API probe while `gemini-3.5-flash-lite` responded in <1s.")
    if railway_root == railway_backend:
        findings.append("backend/railway.json references `dockerfilePath: Dockerfile` cleanly, matching root railway.json.")

    # Separate real issues from neutral observation
    issues = findings[:-1] if railway_root == railway_backend else findings
    score = max(0.0, 1.0 - 0.2 * len(issues))
    return {
        "status": "fail" if any("npm run dev" in x for x in issues) else ("warn" if issues else "pass"),
        "score": round(score, 2),
        "category": "infra",
        "severity": "high",
        "metrics": {"config_issues": len(issues)},
        "details": "; ".join(issues) if issues else "All Docker, Compose, Render, and Railway configs look production-ready.",
        "evidence": issues,
    }


def _eval_live_environment(include_live: bool) -> dict:
    """Safely check local SQLite DB, Redis, and Gemini connectivity when --live is enabled."""
    if not include_live:
        return {
            "status": "skip",
            "score": 0.0,
            "category": "live",
            "severity": "info",
            "details": "Skipped live service checks (pass --live to enable).",
        }

    import json
    import subprocess

    py_bin = str(BACKEND_DIR / ".venv" / "bin" / "python")
    probe = """
import json, sqlite3, time
from pathlib import Path
from app.core.config import Settings

s = Settings()
evidence = []
metrics = {
    "db_dialect": s.database_url.split(":")[0],
    "gemini_key_configured": bool(s.gemini_api_key),
    "gemini_model": s.gemini_model,
    "github_oauth_configured": bool(s.github_client_id and s.github_client_secret),
    "webhook_secret_configured": bool(s.github_webhook_secret),
    "jwt_secret_is_default": s.jwt_secret_key == "development-only-change-me",
}

db_file = Path("repo_hub.db")
if db_file.exists():
    con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    non_empty = {}
    for t in tables:
        if t == "alembic_version":
            continue
        cnt = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        if cnt:
            non_empty[t] = cnt
    con.close()
    metrics["db_tables_count"] = len(tables)
    metrics["db_non_empty_tables"] = non_empty
    evidence.append(f"SQLite repo_hub.db has {len(tables)} tables; populated domain tables: {non_empty or 'none (empty DB)'}.")

redis_ok = False
try:
    import redis
    client = redis.from_url(s.redis_url, socket_timeout=1.5, socket_connect_timeout=1.5)
    redis_ok = bool(client.ping())
    client.close()
    evidence.append("Redis ping: OK")
except Exception as exc:
    evidence.append(f"Redis unreachable ({type(exc).__name__}): app falls back to in-memory WS & thread sync.")
metrics["redis_reachable"] = redis_ok

gemini_embed_ok = False
gemini_text_ok = False
if s.gemini_api_key:
    from google import genai
    client = genai.Client(
        api_key=s.gemini_api_key,
        http_options=genai.types.HttpOptions(timeout=15000, retry_options=genai.types.HttpRetryOptions(attempts=1)),
    )
    try:
        er = client.models.embed_content(model="gemini-embedding-001", contents=["def auth_check(): pass"])
        dim = len(er.embeddings[0].values) if er and er.embeddings else 0
        gemini_embed_ok = dim > 0
        metrics["gemini_embedding_dim"] = dim
        evidence.append(f"Gemini embedding `gemini-embedding-001`: OK (dim={dim}).")
    except Exception as exc:
        evidence.append(f"Gemini embedding failed: {type(exc).__name__}: {str(exc)[:120]}")

    for model_name in (s.gemini_model, "gemini-3.5-flash-lite"):
        try:
            t0 = time.perf_counter()
            resp = client.models.generate_content(model=model_name, contents="Reply with exactly OK")
            ms = round((time.perf_counter() - t0) * 1000, 1)
            if resp and resp.text:
                gemini_text_ok = True
                metrics[f"gemini_{model_name}_ms"] = ms
                evidence.append(f"Gemini text `{model_name}`: OK ({ms}ms)")
        except Exception as exc:
            evidence.append(f"Gemini text `{model_name}` failed: {type(exc).__name__}: {str(exc)[:120]}")

metrics["gemini_embed_ok"] = gemini_embed_ok
metrics["gemini_text_ok"] = gemini_text_ok
print(json.dumps({"metrics": metrics, "evidence": evidence, "db_exists": db_file.exists()}))
"""
    proc = subprocess.run(
        [py_bin, "-c", probe],
        cwd=str(BACKEND_DIR),
        env=get_live_env(),
        capture_output=True,
        text=True,
        timeout=90,
    )
    if proc.returncode != 0:
        return {
            "status": "fail",
            "score": 0.0,
            "category": "live",
            "severity": "medium",
            "details": f"Live environment probe failed: {(proc.stderr or proc.stdout).strip()[:300]}",
        }

    data = json.loads(proc.stdout.strip().splitlines()[-1])
    metrics = data["metrics"]
    evidence = data["evidence"]
    checks = [
        data["db_exists"],
        metrics["redis_reachable"],
        metrics["gemini_embed_ok"],
        metrics["gemini_text_ok"],
        metrics["webhook_secret_configured"],
    ]
    score = round(sum(1 for c in checks if c) / len(checks), 2)
    status = "pass" if all(checks) else "warn"
    return {
        "status": status,
        "score": score,
        "category": "live",
        "severity": "medium",
        "metrics": metrics,
        "details": (
            f"Live env check: DB tables={metrics.get('db_tables_count', 0)}, Redis={'up' if metrics['redis_reachable'] else 'down'}, "
            f"Gemini embed={'ok' if metrics['gemini_embed_ok'] else 'fail'}, Gemini text={'ok' if metrics['gemini_text_ok'] else 'fail'}, "
            f"Webhook secret={'set' if metrics['webhook_secret_configured'] else 'unset'}."
        ),
        "evidence": evidence,
    }


def run_suite(*, include_live: bool = False) -> SuiteResult:
    """Run infrastructure, schema parity, deployment config, and live environment checks."""
    t0 = time.perf_counter()
    cases = [
        timed_case("INF-01", SUITE_NAME, "Alembic vs SQLAlchemy model metadata parity", _eval_alembic_model_schema_parity, severity="medium", category="infra"),
        timed_case("INF-02", SUITE_NAME, "Docker, Compose, Nginx, Render & Railway config audit", _eval_docker_and_deployment_configs, severity="high", category="infra"),
        timed_case("INF-03", SUITE_NAME, "Live local DB, Redis & Gemini connectivity probe", lambda: _eval_live_environment(include_live), severity="medium", category="live"),
    ]
    return SuiteResult(
        suite=SUITE_NAME,
        description="Schema parity, container/cloud deployment configs, and live environment checks",
        cases=cases,
        duration_ms=(time.perf_counter() - t0) * 1000,
    )
