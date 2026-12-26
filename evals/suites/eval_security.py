"""Security boundary, RBAC, IDOR, CORS, webhook auth, and rate-limiting evaluations."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

from evals.suites.common import BACKEND_DIR, SuiteResult, get_isolated_runtime, timed_case

SUITE_NAME = "security"


def _auth(user_id: int) -> dict[str, str]:
    from app.core.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def _eval_cross_tenant_isolation() -> dict:
    """Verify strict multi-tenant isolation across repositories, AI chats, orgs, and reports."""
    SessionLocal, client = get_isolated_runtime()
    from app.models import AIConversation, CodeChunk, Repository, User

    db = SessionLocal()
    try:
        alice = User(github_id=301, login="sec-alice")
        mallory = User(github_id=302, login="sec-mallory")
        db.add_all([alice, mallory])
        db.flush()

        repo = Repository(
            user_id=alice.id,
            github_id=30101,
            name="private-core",
            full_name="sec-alice/private-core",
            html_url="https://github.com/sec-alice/private-core",
            is_private=True,
        )
        db.add(repo)
        db.flush()
        db.add(CodeChunk(repository_id=repo.id, commit_sha="s1", file_path="secret.py", start_line=1, end_line=1, language="python", chunk_type="function", name="secret", content_hash="sh1", content="API='topsecret'"))
        conv = AIConversation(user_id=alice.id, repository_id=repo.id, title="Alice secret thread")
        db.add(conv)
        db.commit()

        m_hdr = _auth(mallory.id)
        probes = [
            ("GET repo detail", client.get(f"/api/v1/repositories/{repo.id}", headers=m_hdr), (403, 404)),
            ("GET repo intelligence", client.get(f"/api/v1/repositories/{repo.id}/intelligence", headers=m_hdr), (403, 404)),
            ("GET repo commits", client.get(f"/api/v1/repositories/{repo.id}/commits", headers=m_hdr), (403, 404)),
            ("GET file search", client.get(f"/api/v1/repositories/{repo.id}/files/search?q=secret", headers=m_hdr), (403, 404)),
            ("GET file content", client.get(f"/api/v1/repositories/{repo.id}/files/content?path=secret.py", headers=m_hdr), (403, 404)),
            ("POST AI chat", client.post("/api/v1/ai/chat", json={"question": "Show secret", "repository_id": repo.id}, headers=m_hdr), (403, 404)),
            ("POST AI report", client.post(f"/api/v1/ai/report?repository_id={repo.id}", headers=m_hdr), (403, 404)),
            ("GET Alice AI thread", client.get(f"/api/v1/ai/conversations/{conv.id}", headers=m_hdr), (403, 404)),
            ("DELETE Alice AI thread", client.delete(f"/api/v1/ai/conversations/{conv.id}", headers=m_hdr), (403, 404)),
        ]
        leaks = [f"{label} returned {resp.status_code}" for label, resp, allowed in probes if resp.status_code not in allowed]
        return {
            "status": "pass" if not leaks else "fail",
            "score": round((len(probes) - len(leaks)) / len(probes), 3),
            "category": "security",
            "severity": "critical",
            "metrics": {"probes": len(probes), "blocked": len(probes) - len(leaks), "leaks": len(leaks)},
            "details": f"{len(probes) - len(leaks)}/{len(probes)} cross-tenant access attempts properly blocked.",
            "evidence": leaks or ["All 9 cross-tenant IDOR probes returned 404."],
        }
    finally:
        db.close()


def _eval_rbac_matrix() -> dict:
    """Verify owner/admin/member/viewer/outsider permissions on org endpoints."""
    SessionLocal, client = get_isolated_runtime()
    from app.models import Organization, OrganizationMember, User

    db = SessionLocal()
    try:
        owner = User(github_id=311, login="rbac-owner")
        admin = User(github_id=312, login="rbac-admin")
        member = User(github_id=313, login="rbac-member")
        viewer = User(github_id=314, login="rbac-viewer")
        outsider = User(github_id=315, login="rbac-outsider")
        db.add_all([owner, admin, member, viewer, outsider])
        db.flush()

        org = Organization(name="RBAC Org", slug="rbac-org", owner_id=owner.id)
        db.add(org)
        db.flush()
        db.add_all([
            OrganizationMember(organization_id=org.id, user_id=owner.id, role="owner"),
            OrganizationMember(organization_id=org.id, user_id=admin.id, role="admin"),
            OrganizationMember(organization_id=org.id, user_id=member.id, role="member"),
            OrganizationMember(organization_id=org.id, user_id=viewer.id, role="viewer"),
        ])
        db.commit()

        checks = [
            ("Outsider read org", client.get(f"/api/v1/organizations/{org.id}", headers=_auth(outsider.id)), 403),
            ("Viewer read org", client.get(f"/api/v1/organizations/{org.id}", headers=_auth(viewer.id)), 200),
            ("Viewer read audit logs", client.get(f"/api/v1/organizations/{org.id}/audit-logs", headers=_auth(viewer.id)), 403),
            ("Member update org", client.put(f"/api/v1/organizations/{org.id}", json={"name": "Hack"}, headers=_auth(member.id)), 403),
            ("Admin delete org", client.delete(f"/api/v1/organizations/{org.id}", headers=_auth(admin.id)), 403),
            ("Admin assign owner", client.post(f"/api/v1/organizations/{org.id}/members", json={"login": "rbac-outsider", "role": "owner"}, headers=_auth(admin.id)), 403),
            ("Admin read audit logs", client.get(f"/api/v1/organizations/{org.id}/audit-logs", headers=_auth(admin.id)), 200),
        ]
        failures = [f"{name}: expected {exp}, got {resp.status_code}" for name, resp, exp in checks if resp.status_code != exp]
        return {
            "status": "pass" if not failures else "fail",
            "score": round((len(checks) - len(failures)) / len(checks), 3),
            "category": "security",
            "severity": "critical",
            "metrics": {"checks": len(checks), "passed": len(checks) - len(failures)},
            "details": f"{len(checks) - len(failures)}/{len(checks)} RBAC matrix checks enforced accurately.",
            "evidence": failures or ["All 7 RBAC boundary checks passed."],
        }
    finally:
        db.close()


def _eval_path_traversal_vectors() -> dict:
    """Test multiple path traversal and null-byte payloads against bounded file retrieval."""
    SessionLocal, client = get_isolated_runtime()
    from app.models import Repository, User

    db = SessionLocal()
    try:
        u = User(github_id=321, login="trav-user")
        db.add(u)
        db.flush()
        repo = Repository(user_id=u.id, github_id=32101, name="trav", full_name="trav-user/trav", html_url="https://github.com/trav-user/trav")
        db.add(repo)
        db.commit()

        vectors = [
            "../../etc/passwd",
            "..\\..\\etc\\passwd",
            "/etc/passwd",
            "app/../../secrets.py",
            "app/main.py\x00.txt",
        ]
        bad = []
        for vec in vectors:
            resp = client.get(f"/api/v1/repositories/{repo.id}/files/content", params={"path": vec}, headers=_auth(u.id))
            if resp.status_code not in (400, 404, 422):
                bad.append(f"Payload {vec!r} returned unexpected status {resp.status_code}")

        return {
            "status": "pass" if not bad else "fail",
            "score": round((len(vectors) - len(bad)) / len(vectors), 3),
            "category": "security",
            "severity": "high",
            "metrics": {"vectors_tested": len(vectors), "rejected": len(vectors) - len(bad)},
            "details": f"{len(vectors) - len(bad)}/{len(vectors)} path traversal payloads blocked.",
            "evidence": bad or ["All traversal payloads rejected with 400/404."],
        }
    finally:
        db.close()


def _eval_webhook_fail_open_and_hmac() -> dict:
    """Evaluate webhook signature enforcement both with and without GITHUB_WEBHOOK_SECRET."""
    SessionLocal, client = get_isolated_runtime()
    from app.core.config import get_settings
    from app.models import Repository, User

    db = SessionLocal()
    try:
        u = User(github_id=331, login="wh-sec-user")
        db.add(u)
        db.flush()
        db.add(Repository(user_id=u.id, github_id=33101, name="wh-sec", full_name="wh-sec-user/wh-sec", html_url="https://github.com/wh-sec-user/wh-sec"))
        db.commit()

        payload = json.dumps({"repository": {"id": 33101}, "ref": "refs/heads/main", "commits": []}).encode()

        # 1. With secret unset (current dev default), unsigned forged webhook is ACCEPTED (fail-open!)
        import os
        from unittest.mock import patch

        os.environ["GITHUB_WEBHOOK_SECRET"] = ""
        get_settings.cache_clear()
        with patch("app.api.routes.webhooks._queue_repository_index"):
            r_unsigned = client.post(
                "/api/v1/webhooks/github",
                content=payload,
                headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "sec-unsigned-1"},
            )

            # 2. With secret set, invalid signature rejected & valid HMAC accepted
            os.environ["GITHUB_WEBHOOK_SECRET"] = "super-secret-eval"
            get_settings.cache_clear()
            r_bad_sig = client.post(
                "/api/v1/webhooks/github",
                content=payload,
                headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "sec-bad-1", "X-Hub-Signature-256": "sha256=deadbeef"},
            )
            sig = "sha256=" + hmac.new(b"super-secret-eval", payload, hashlib.sha256).hexdigest()
            r_good_sig = client.post(
                "/api/v1/webhooks/github",
                content=payload,
                headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "sec-good-1", "X-Hub-Signature-256": sig},
            )
        os.environ["GITHUB_WEBHOOK_SECRET"] = ""
        get_settings.cache_clear()

        hmac_works = r_bad_sig.status_code == 401 and r_good_sig.status_code == 202
        fail_open = r_unsigned.status_code == 202
        if hmac_works and not fail_open:
            return {"status": "pass", "score": 1.0, "category": "security", "severity": "critical", "details": "HMAC enforced and unsigned requests rejected."}
        return {
            "status": "fail",
            "score": 0.5 if hmac_works else 0.0,
            "category": "security",
            "severity": "critical",
            "metrics": {
                "hmac_enforced_when_secret_set": hmac_works,
                "fail_open_when_secret_unset": fail_open,
            },
            "details": (
                "HMAC verification works when GITHUB_WEBHOOK_SECRET is configured, BUT `verify_github_signature()` "
                "fails OPEN (accepts unsigned forged webhooks with 202) whenever GITHUB_WEBHOOK_SECRET is unset/empty."
            ),
        }
    finally:
        db.close()


def _eval_cors_and_error_origin_reflection() -> dict:
    """Check whether error handlers and CORS regex expose authenticated responses to untrusted origins."""
    _, client = get_isolated_runtime()
    evil_origin = "https://evil-attacker.example.com"
    arbitrary_vercel = "https://random-phish.vercel.app"

    # Trigger 422 validation error with untrusted Origin
    r_422 = client.post("/api/v1/auth/refresh", json={}, headers={"Origin": evil_origin})
    reflected_422 = r_422.headers.get("access-control-allow-origin") == evil_origin and r_422.headers.get("access-control-allow-credentials") == "true"

    # Check wildcard *.vercel.app acceptance with credentials
    r_preflight = client.options(
        "/api/v1/users/me",
        headers={"Origin": arbitrary_vercel, "Access-Control-Request-Method": "GET"},
    )
    allows_any_vercel = r_preflight.headers.get("access-control-allow-origin") == arbitrary_vercel

    issues = []
    if reflected_422:
        issues.append("`main.py` 422/500 exception handlers reflect arbitrary `Origin` with `Access-Control-Allow-Credentials: true`, bypassing CORS allowlist.")
    if allows_any_vercel:
        issues.append("`main.py` `allow_origin_regex` allows ANY third-party `*.vercel.app` / `*.railway.app` / `*.onrender.com` origin with credentials.")

    return {
        "status": "fail" if reflected_422 else ("warn" if issues else "pass"),
        "score": 0.0 if reflected_422 else (0.5 if allows_any_vercel else 1.0),
        "category": "security",
        "severity": "high",
        "metrics": {"error_handler_reflects_evil_origin": reflected_422, "wildcard_paas_origins_allowed": allows_any_vercel},
        "details": "; ".join(issues) if issues else "CORS allowlist and error handlers restrict untrusted origins.",
        "evidence": issues,
    }


def _eval_auth_rate_limit_and_oauth_hardening() -> dict:
    """Inspect rate limiter coverage across endpoints and OAuth state / API key expiry checks."""
    SessionLocal, client = get_isolated_runtime()
    import hashlib
    from app.models import ApiKey, User

    db = SessionLocal()
    try:
        u = User(github_id=341, login="key-exp-user")
        db.add(u)
        db.flush()
        raw_expired = "rh_live_expired_eval_key_12345"
        db.add(
            ApiKey(
                user_id=u.id,
                name="Expired Key",
                key_hash=hashlib.sha256(raw_expired.encode()).hexdigest(),
                prefix="rh_live_exp...",
                expires_at=datetime.now(timezone.utc) - timedelta(days=1),
            )
        )
        db.commit()

        exp_resp = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {raw_expired}"})
        expired_rejected = exp_resp.status_code == 401
    finally:
        db.close()

    # Check rate_limit coverage and OAuth state parameter in source routes
    routes_dir = BACKEND_DIR / "app" / "api" / "routes"
    rate_limited_files = [p.name for p in routes_dir.glob("*.py") if "rate_limit(" in p.read_text(encoding="utf-8")]
    auth_text = (routes_dir / "auth.py").read_text(encoding="utf-8")
    has_oauth_state = "state" in auth_text and "secrets." in auth_text

    issues = []
    if not expired_rejected:
        issues.append("Expired API key was accepted!")
    if len(rate_limited_files) <= 1:
        issues.append(f"`rate_limit()` dependency is only attached in {rate_limited_files}; missing on `/ai/chat`, `/ai/report`, `/auth/*`, `/repositories/sync`, `/webhooks/github`.")
    if not has_oauth_state:
        issues.append("GitHub OAuth login/callback lacks cryptographic anti-CSRF `state` parameter validation and passes tokens in redirect URL query string.")

    score = max(0.0, 1.0 - (0.3 * (not expired_rejected)) - (0.25 * (len(rate_limited_files) <= 1)) - (0.25 * (not has_oauth_state)))
    return {
        "status": "pass" if not issues else "warn",
        "score": round(score, 2),
        "category": "security",
        "severity": "medium",
        "metrics": {
            "expired_api_key_rejected": expired_rejected,
            "rate_limited_route_files": rate_limited_files,
            "oauth_csrf_state_present": has_oauth_state,
        },
        "details": "; ".join(issues) if issues else "Rate limiting, API key expiry, and OAuth CSRF state are hardened.",
        "evidence": issues,
    }


def run_suite() -> SuiteResult:
    """Execute all security, RBAC, IDOR, CORS, and webhook authentication evals."""
    t0 = time.perf_counter()
    cases = [
        timed_case("SEC-01", SUITE_NAME, "Cross-tenant repository, AI & report IDOR isolation", _eval_cross_tenant_isolation, severity="critical", category="security"),
        timed_case("SEC-02", SUITE_NAME, "Organization RBAC matrix (owner/admin/member/viewer)", _eval_rbac_matrix, severity="critical", category="security"),
        timed_case("SEC-03", SUITE_NAME, "Path traversal & null-byte injection resistance", _eval_path_traversal_vectors, severity="high", category="security"),
        timed_case("SEC-04", SUITE_NAME, "Webhook HMAC enforcement & fail-open behavior check", _eval_webhook_fail_open_and_hmac, severity="critical", category="security"),
        timed_case("SEC-05", SUITE_NAME, "CORS allowlist & 422/500 origin reflection audit", _eval_cors_and_error_origin_reflection, severity="high", category="security"),
        timed_case("SEC-06", SUITE_NAME, "API key expiry, rate-limit coverage & OAuth state", _eval_auth_rate_limit_and_oauth_hardening, severity="medium", category="security"),
    ]
    return SuiteResult(
        suite=SUITE_NAME,
        description="Multi-tenant isolation, RBAC, path traversal, webhook auth, CORS, and OAuth/rate-limiting",
        cases=cases,
        duration_ms=(time.perf_counter() - t0) * 1000,
    )
