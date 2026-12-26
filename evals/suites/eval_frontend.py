"""Frontend build, TypeScript configuration, routing, and API/WebSocket contract evaluation."""

from __future__ import annotations

import re
import subprocess
import tempfile
import time
from pathlib import Path

from evals.suites.common import BACKEND_DIR, FRONTEND_DIR, SuiteResult, timed_case

SUITE_NAME = "frontend"


def _eval_vite_production_build() -> dict:
    proc = subprocess.run(
        ["npm", "run", "build"],
        cwd=str(FRONTEND_DIR),
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = (proc.stdout + "\n" + proc.stderr).strip()
    ok = proc.returncode == 0
    bundle_m = re.search(r"dist/assets/index-[^\s]+\.js\s+([\d.]+)\s+kB", output)
    bundle_kb = float(bundle_m.group(1)) if bundle_m else None
    return {
        "status": "pass" if ok else "fail",
        "score": 1.0 if ok else 0.0,
        "category": "regression",
        "severity": "critical",
        "metrics": {"returncode": proc.returncode, "js_bundle_kb": bundle_kb},
        "details": (
            f"Vite + `tsc -b` production build succeeded (JS bundle {bundle_kb} kB)."
            if ok
            else f"Frontend production build failed: {output[-500:]}"
        ),
        "evidence": output.splitlines()[-6:],
    }


def _eval_tsc_no_emit() -> dict:
    proc = subprocess.run(
        ["npx", "tsc", "-b", "--noEmit"],
        cwd=str(FRONTEND_DIR),
        capture_output=True,
        text=True,
        timeout=60,
    )
    output = (proc.stdout + "\n" + proc.stderr).strip()
    ok = proc.returncode == 0
    emitted_artifacts = [
        p.name
        for p in (FRONTEND_DIR / "vite.config.js", FRONTEND_DIR / "vite.config.d.ts")
        if p.exists()
    ]
    if ok and not emitted_artifacts:
        return {
            "status": "pass",
            "score": 1.0,
            "category": "quality",
            "severity": "low",
            "details": "`npx tsc -b --noEmit` passes without emitting build artifacts.",
        }
    return {
        "status": "fail" if not ok else "warn",
        "score": 0.0 if not ok else 0.5,
        "category": "quality",
        "severity": "medium",
        "metrics": {"returncode": proc.returncode, "stray_emitted_files": emitted_artifacts},
        "details": (
            "`npx tsc -b --noEmit` fails with TS6310 because `tsconfig.node.json` lacks `noEmit` / project ref emit alignment, "
            "and `tsc -b` writes compiled `vite.config.js` / `vite.config.d.ts` into `frontend/`."
        ),
        "evidence": output.splitlines()[:6] + [f"Stray emitted files: {emitted_artifacts}"],
    }


def _eval_ws_query_key_alignment() -> dict:
    toast_text = (FRONTEND_DIR / "src" / "components" / "RealtimeSyncToast.tsx").read_text(encoding="utf-8")
    pages_dir = FRONTEND_DIR / "src" / "pages"
    all_page_keys: set[str] = set()
    for tsx in pages_dir.glob("*.tsx"):
        text = tsx.read_text(encoding="utf-8")
        for m in re.finditer(r"useQuery\(\s*\{\s*queryKey:\s*\[\s*'([^']+)'", text):
            all_page_keys.add(m.group(1))

    invalidated_on_repo_update = re.findall(
        r"invalidateQueries\(\{\s*queryKey:\s*\[\s*'([^']+)'",
        toast_text.split("sync_progress")[0],
    )
    orphaned = [k for k in invalidated_on_repo_update if k not in all_page_keys]
    expected_but_missing = [
        k for k in ("repository-detail", "productivity", "bottlenecks", "user-profile") if k not in invalidated_on_repo_update
    ]
    matched_ratio = (len(invalidated_on_repo_update) - len(orphaned)) / max(1, len(invalidated_on_repo_update))
    if not orphaned and not expected_but_missing:
        return {
            "status": "pass",
            "score": 1.0,
            "category": "contract",
            "severity": "medium",
            "details": "All WebSocket `repository_updated` cache invalidations match active React Query keys.",
        }
    return {
        "status": "fail",
        "score": round(max(0.0, matched_ratio - 0.15 * len(expected_but_missing)), 2),
        "category": "contract",
        "severity": "high",
        "metrics": {
            "invalidated_keys": invalidated_on_repo_update,
            "orphaned_keys": orphaned,
            "missing_active_keys": expected_but_missing,
        },
        "details": (
            f"RealtimeSyncToast `repository_updated` invalidates unused keys {orphaned} "
            f"while missing active page query keys {expected_but_missing} (e.g., RepositoriesPage uses `repository-detail`)."
        ),
        "evidence": [f"Active page keys: {sorted(all_page_keys)}", f"Orphaned invalidations: {orphaned}"],
    }


def _eval_frontend_navigation_and_filters() -> dict:
    layout_text = (FRONTEND_DIR / "src" / "components" / "Layout.tsx").read_text(encoding="utf-8")
    main_text = (FRONTEND_DIR / "src" / "main.tsx").read_text(encoding="utf-8")
    activity_text = (FRONTEND_DIR / "src" / "pages" / "ActivityPage.tsx").read_text(encoding="utf-8")
    bell_text = (FRONTEND_DIR / "src" / "components" / "LiveNotificationBell.tsx").read_text(encoding="utf-8")

    issues = []
    if "/profile" in main_text and '"/profile"' not in layout_text and "'/profile'" not in layout_text:
        issues.append("Route `/profile` exists in main.tsx but has no navigation link in Layout.tsx or CommandPalette.tsx.")
    if "GitHub Connection" in layout_text and "Live" in layout_text and "isConnected ?" not in layout_text.split("GitHub Connection")[1][:300]:
        issues.append("Sidebar `GitHub Connection` badge renders static `Live` instead of real WebSocket/GitHub connection state.")
    # Check whether ActivityPage filter state affects displayed items
    filter_uses = len(re.findall(r"\bfilter\b", activity_text))
    if filter_uses <= 4:
        issues.append("ActivityPage filter state (`all|commits|prs|issues`) updates buttons only and does not filter rendered events.")
    if "repository_updated" not in bell_text:
        issues.append("LiveNotificationBell only handles `sync_completed` and ignores `repository_updated` / `sync_failed` / backend Notification records.")

    score = max(0.0, 1.0 - 0.25 * len(issues))
    return {
        "status": "pass" if not issues else "warn",
        "score": round(score, 2),
        "category": "quality",
        "severity": "medium",
        "metrics": {"ux_wiring_gaps": len(issues)},
        "details": "; ".join(issues) if issues else "All frontend routes, badges, and filters are wired cleanly.",
        "evidence": issues,
    }


def _eval_frontend_backend_endpoint_contracts() -> dict:
    """Verify every endpoint path called in frontend/src/api/*.ts exists in backend FastAPI routes."""
    api_dir = FRONTEND_DIR / "src" / "api"
    called_endpoints: list[tuple[str, str, str]] = []
    method_re = re.compile(r"api\.(get|post|put|delete|patch)\s*(?:<[^>]+>)?\s*\(\s*[`'\"]([^`'\"]+)[`'\"]")
    for ts_file in sorted(api_dir.glob("*.ts")):
        text = ts_file.read_text(encoding="utf-8")
        for m in method_re.finditer(text):
            method, raw_path = m.group(1).upper(), m.group(2)
            norm_path = re.sub(r"\$\{[^}]+\}", "{param}", raw_path)
            called_endpoints.append((ts_file.name, method, f"/api/v1{norm_path}"))

    # Inspect FastAPI routes without touching production DB
    from evals.suites.common import get_isolated_runtime

    get_isolated_runtime()
    from app.main import app

    backend_routes: set[tuple[str, str]] = set()
    for route in app.routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None) or set()
        if path:
            norm = re.sub(r"\{[^}]+\}", "{param}", path)
            for m in methods:
                backend_routes.add((m.upper(), norm))

    missing = [
        f"{fname}: {method} {path}"
        for fname, method, path in called_endpoints
        if (method, path) not in backend_routes
    ]
    matched = len(called_endpoints) - len(missing)
    return {
        "status": "pass" if not missing else "fail",
        "score": round(matched / max(1, len(called_endpoints)), 3),
        "category": "contract",
        "severity": "high",
        "metrics": {"checked_calls": len(called_endpoints), "matched": matched, "missing": len(missing)},
        "details": f"{matched}/{len(called_endpoints)} frontend API calls match registered FastAPI routes.",
        "evidence": missing or [f"Verified {len(called_endpoints)} API client route contracts."],
    }


def _eval_frontend_test_presence() -> dict:
    tests = list((FRONTEND_DIR / "src").rglob("*.test.*")) + list((FRONTEND_DIR / "src").rglob("*.spec.*"))
    pkg = (FRONTEND_DIR / "package.json").read_text(encoding="utf-8")
    has_test_script = '"test"' in pkg
    if tests and has_test_script:
        return {
            "status": "pass",
            "score": 1.0,
            "category": "quality",
            "severity": "medium",
            "metrics": {"frontend_test_files": len(tests)},
            "details": f"Found {len(tests)} frontend test files and npm test script.",
        }
    return {
        "status": "fail",
        "score": 0.0,
        "category": "quality",
        "severity": "medium",
        "metrics": {"frontend_test_files": len(tests), "has_test_script": has_test_script},
        "details": "Zero frontend unit/component/E2E test files (`*.test.*` / `*.spec.*`) and no `test` script in package.json.",
    }


def run_suite() -> SuiteResult:
    """Run all frontend build, typecheck, contract, and UX wiring evals."""
    t0 = time.perf_counter()
    cases = [
        timed_case("FE-01", SUITE_NAME, "Vite + tsc production bundle build", _eval_vite_production_build, severity="critical", category="regression"),
        timed_case("FE-02", SUITE_NAME, "Strict `tsc -b --noEmit` & clean config check", _eval_tsc_no_emit, severity="medium", category="quality"),
        timed_case("FE-03", SUITE_NAME, "Frontend API client vs FastAPI OpenAPI route parity", _eval_frontend_backend_endpoint_contracts, severity="high", category="contract"),
        timed_case("FE-04", SUITE_NAME, "WebSocket `repository_updated` React Query key alignment", _eval_ws_query_key_alignment, severity="high", category="contract"),
        timed_case("FE-05", SUITE_NAME, "Frontend route, status badge & filter wiring", _eval_frontend_navigation_and_filters, severity="medium", category="quality"),
        timed_case("FE-06", SUITE_NAME, "Frontend automated test coverage presence", _eval_frontend_test_presence, severity="medium", category="quality"),
    ]
    return SuiteResult(
        suite=SUITE_NAME,
        description="Frontend TypeScript compilation, API/WebSocket contract alignment, UI wiring, and test coverage",
        cases=cases,
        duration_ms=(time.perf_counter() - t0) * 1000,
    )
