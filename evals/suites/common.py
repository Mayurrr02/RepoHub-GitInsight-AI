"""Shared data structures, isolated DB setup, and scoring utilities for RepoHub evals."""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"

_ORIGINAL_ENV = os.environ.copy()
_ISOLATED_TMP_DIR: str | None = None


def get_live_env() -> dict[str, str]:
    """Return process environment as it existed before offline isolation overrides."""
    return _ORIGINAL_ENV.copy()


def ensure_backend_on_path() -> None:
    """Ensure the backend package root is importable."""
    backend_str = str(BACKEND_DIR)
    if backend_str not in sys.path:
        sys.path.insert(0, backend_str)


def _cleanup_tmp_dir() -> None:
    global _ISOLATED_TMP_DIR
    if _ISOLATED_TMP_DIR and Path(_ISOLATED_TMP_DIR).exists():
        shutil.rmtree(_ISOLATED_TMP_DIR, ignore_errors=True)
        _ISOLATED_TMP_DIR = None


atexit.register(_cleanup_tmp_dir)


@dataclass
class EvalCaseResult:
    """Single deterministic or live evaluation case outcome."""

    case_id: str
    suite: str
    title: str
    status: str  # "pass" | "fail" | "warn" | "skip"
    score: float  # 0.0 to 1.0
    severity: str = "medium"  # "critical" | "high" | "medium" | "low" | "info"
    category: str = "regression"  # "regression" | "quality" | "security" | "contract" | "infra" | "live"
    duration_ms: float = 0.0
    metrics: dict[str, Any] = field(default_factory=dict)
    details: str = ""
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SuiteResult:
    """Aggregated evaluation result for one subsystem suite."""

    suite: str
    description: str
    cases: list[EvalCaseResult] = field(default_factory=list)
    duration_ms: float = 0.0

    @property
    def passed(self) -> int:
        return sum(1 for c in self.cases if c.status == "pass")

    @property
    def failed(self) -> int:
        return sum(1 for c in self.cases if c.status == "fail")

    @property
    def warned(self) -> int:
        return sum(1 for c in self.cases if c.status == "warn")

    @property
    def skipped(self) -> int:
        return sum(1 for c in self.cases if c.status == "skip")

    @property
    def score_pct(self) -> float:
        scored = [c for c in self.cases if c.status != "skip"]
        if not scored:
            return 0.0
        return round(100.0 * sum(c.score for c in scored) / len(scored), 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "suite": self.suite,
            "description": self.description,
            "duration_ms": round(self.duration_ms, 2),
            "passed": self.passed,
            "failed": self.failed,
            "warned": self.warned,
            "skipped": self.skipped,
            "score_pct": self.score_pct,
            "cases": [c.to_dict() for c in self.cases],
        }


def timed_case(
    case_id: str,
    suite: str,
    title: str,
    fn: Callable[[], dict[str, Any]],
    *,
    severity: str = "medium",
    category: str = "quality",
) -> EvalCaseResult:
    """Execute an eval check function and normalize exceptions into failed cases."""
    t0 = time.perf_counter()
    try:
        out = fn()
        duration = round((time.perf_counter() - t0) * 1000, 2)
        return EvalCaseResult(
            case_id=case_id,
            suite=suite,
            title=title,
            status=out["status"],
            score=float(out.get("score", 1.0 if out["status"] == "pass" else 0.0)),
            severity=out.get("severity", severity),
            category=out.get("category", category),
            duration_ms=duration,
            metrics=out.get("metrics", {}),
            details=out.get("details", ""),
            evidence=out.get("evidence", []),
        )
    except Exception as exc:
        duration = round((time.perf_counter() - t0) * 1000, 2)
        return EvalCaseResult(
            case_id=case_id,
            suite=suite,
            title=title,
            status="fail",
            score=0.0,
            severity=severity,
            category=category,
            duration_ms=duration,
            details=f"Unhandled exception during eval: {type(exc).__name__}: {exc}",
        )


def init_isolated_offline_env(tmp_dir: str | None = None) -> str:
    """Configure an isolated SQLite DB and offline API env before importing backend app."""
    global _ISOLATED_TMP_DIR
    if tmp_dir is None:
        if _ISOLATED_TMP_DIR is None:
            _ISOLATED_TMP_DIR = tempfile.mkdtemp(prefix="repohub_eval_offline_")
        tmp_dir = _ISOLATED_TMP_DIR

    db_path = str(Path(tmp_dir) / "eval_isolated.db")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["GEMINI_API_KEY"] = ""
    os.environ["OPENAI_API_KEY"] = ""
    os.environ["REDIS_URL"] = "redis://127.0.0.1:6399/0"
    os.environ["GITHUB_WEBHOOK_SECRET"] = ""
    ensure_backend_on_path()

    from app.core.config import get_settings

    get_settings.cache_clear()
    from app.db.base import Base
    from app.db.session import engine
    import app.models  # noqa: F401

    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return db_path


def get_isolated_runtime():
    """Return `(SessionLocal, TestClient)` bound to a freshly reset isolated SQLite DB."""
    init_isolated_offline_env()
    from fastapi.testclient import TestClient
    from app.db.session import SessionLocal
    from app.main import app

    return SessionLocal, TestClient(app)
