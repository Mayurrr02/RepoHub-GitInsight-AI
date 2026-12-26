"""Backend automated test suite and Alembic migration lifecycle evaluation."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from evals.suites.common import BACKEND_DIR, SuiteResult, timed_case

SUITE_NAME = "backend_tests"


def _venv_bin(name: str) -> str:
    candidate = BACKEND_DIR / ".venv" / "bin" / name
    return str(candidate) if candidate.exists() else name


def _run_pytest_suite() -> dict:
    proc = subprocess.run(
        [_venv_bin("pytest"), "-v", "--tb=short"],
        cwd=str(BACKEND_DIR),
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = proc.stdout + "\n" + proc.stderr
    passed_m = re.search(r"(\d+)\s+passed", output)
    failed_m = re.search(r"(\d+)\s+failed", output)
    skipped_m = re.search(r"(\d+)\s+skipped", output)
    warnings_m = re.search(r"(\d+)\s+warning", output)

    passed = int(passed_m.group(1)) if passed_m else 0
    failed = int(failed_m.group(1)) if failed_m else 0
    skipped = int(skipped_m.group(1)) if skipped_m else 0
    warnings = int(warnings_m.group(1)) if warnings_m else 0

    ok = proc.returncode == 0 and failed == 0 and passed > 0
    return {
        "status": "pass" if ok else "fail",
        "score": 1.0 if ok else (passed / max(1, passed + failed)),
        "category": "regression",
        "severity": "critical",
        "metrics": {
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "warnings": warnings,
            "returncode": proc.returncode,
        },
        "details": f"Pytest executed {passed + failed} tests: {passed} passed, {failed} failed, {warnings} warnings.",
        "evidence": output.strip().splitlines()[-12:],
    }


def _run_alembic_roundtrip() -> dict:
    with tempfile.TemporaryDirectory(prefix="repohub_alembic_") as tmpdir:
        tmp_db = Path(tmpdir) / "alembic_eval.db"
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{tmp_db}"

        steps = [
            (["upgrade", "head"], "upgrade head"),
            (["downgrade", "-1"], "downgrade -1"),
            (["upgrade", "head"], "re-upgrade head"),
            (["downgrade", "base"], "downgrade base"),
        ]
        executed = []
        for args, label in steps:
            proc = subprocess.run(
                [_venv_bin("alembic"), *args],
                cwd=str(BACKEND_DIR),
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            executed.append(f"{label}: rc={proc.returncode}")
            if proc.returncode != 0:
                return {
                    "status": "fail",
                    "score": 0.0,
                    "category": "regression",
                    "severity": "critical",
                    "metrics": {"failed_step": label, "returncode": proc.returncode},
                    "details": f"Alembic step '{label}' failed: {(proc.stderr or proc.stdout).strip()[:400]}",
                    "evidence": executed,
                }

        return {
            "status": "pass",
            "score": 1.0,
            "category": "regression",
            "severity": "high",
            "metrics": {"steps_verified": len(steps)},
            "details": "All 7 Alembic revisions upgraded cleanly to head, downgraded -1, re-upgraded, and rolled back to base.",
            "evidence": executed,
        }


def run_suite() -> SuiteResult:
    """Run backend pytest and Alembic migration round-trip checks."""
    t0 = time.perf_counter()
    cases = [
        timed_case("BT-01", SUITE_NAME, "Backend pytest unit & integration suite", _run_pytest_suite, severity="critical", category="regression"),
        timed_case("BT-02", SUITE_NAME, "Alembic 001->007 full upgrade/downgrade cycle", _run_alembic_roundtrip, severity="high", category="regression"),
    ]
    return SuiteResult(
        suite=SUITE_NAME,
        description="Existing backend test suite execution and database migration reversibility",
        cases=cases,
        duration_ms=(time.perf_counter() - t0) * 1000,
    )
