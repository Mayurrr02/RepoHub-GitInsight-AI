import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
import pytest
from app.core.security import create_access_token, create_refresh_token
from app.models import (
    Branch,
    CodeChunk,
    CodeSymbol,
    Commit,
    CommitFileChange,
    Contributor,
    GitHubAccount,
    Issue,
    Language,
    Organization,
    OrganizationMember,
    PullRequest,
    Repository,
    RepositorySyncCursor,
    Review,
    SyncJob,
    User,
)
from app.services.analytics import get_pr_turnaround_metrics
from app.services.code_indexer import index_repository_revision


def _auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id)}"}


def test_openapi_and_docs_endpoints(client):
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 200
    t0 = time.time()
    health = client.get("/health")
    assert health.status_code in (200, 503)
    # Must not block for 6+ seconds when Redis is offline
    assert (time.time() - t0) < 3.0


def test_auth_full_lifecycle(client, db, monkeypatch):
    # Login GET/POST when configured
    from app.core.config import get_settings
    monkeypatch.setenv("GITHUB_CLIENT_ID", "test-client-id")
    get_settings.cache_clear()
    try:
        resp_post = client.post("/api/v1/auth/github/login")
        assert resp_post.status_code == 200
        assert "github.com/login/oauth/authorize" in resp_post.json()["authorization_url"]

        resp_get = client.get("/api/v1/auth/github/login")
        assert resp_get.status_code == 200
        assert "authorization_url" in resp_get.json()

        # Callback error and missing code handling
        err_resp = client.get("/api/v1/auth/github/callback?error=access_denied&error_description=User+denied")
        assert err_resp.status_code == 400

        missing_resp = client.get("/api/v1/auth/github/callback")
        assert missing_resp.status_code == 400

        # Callback success with mocked GitHub OAuth
        with patch("app.api.routes.auth.exchange_code", new=AsyncMock(return_value={"access_token": "gho_abc", "scope": "read:user repo"})), \
             patch("app.api.routes.auth.fetch_user", new=AsyncMock(return_value={"id": 4242, "login": "oauth-dev", "name": "OAuth Dev", "avatar_url": "https://example.com/a.png"})):
            cb_resp = client.get("/api/v1/auth/github/callback?code=valid-code", follow_redirects=False)
            assert cb_resp.status_code == 307
            location = cb_resp.headers["location"]
            assert "/auth/callback?" in location
            assert "access_token=" in location
            assert "refresh_token=" in location

        user = db.query(User).filter(User.login == "oauth-dev").first()
        assert user is not None

        # Refresh & Logout
        refresh_token = create_refresh_token(user.id)
        ref_resp = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
        assert ref_resp.status_code == 200
        new_access = ref_resp.json()["access_token"]

        logout_resp = client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {new_access}"})
        assert logout_resp.status_code == 204
    finally:
        get_settings.cache_clear()


def test_api_key_authentication_works_for_endpoints(client, db):
    user = User(github_id=9100, login="api-key-user", name="Key User")
    db.add(user)
    db.commit()

    # Create API key
    create_resp = client.post(
        "/api/v1/users/me/api-keys",
        json={"name": "CI Key", "expires_in_days": 10},
        headers=_auth(user),
    )
    assert create_resp.status_code == 201
    raw_key = create_resp.json()["raw_key"]

    # Negative expiry rejected
    bad_exp = client.post(
        "/api/v1/users/me/api-keys",
        json={"name": "Bad Key", "expires_in_days": 0},
        headers=_auth(user),
    )
    assert bad_exp.status_code == 422

    # Authenticate protected endpoints with raw_key directly
    me_resp = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {raw_key}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["login"] == "api-key-user"

    dev_resp = client.get("/api/v1/analytics/developer", headers={"Authorization": f"Bearer {raw_key}"})
    assert dev_resp.status_code == 200

    # Verify last_used_at was updated
    keys_resp = client.get("/api/v1/users/me/api-keys", headers=_auth(user))
    assert keys_resp.status_code == 200
    assert keys_resp.json()[0]["last_used_at"] is not None

    # Invalid API key rejected
    bad_resp = client.get("/api/v1/users/me", headers={"Authorization": "Bearer rh_live_invalidtoken"})
    assert bad_resp.status_code == 401


def test_all_repository_and_analytics_endpoints(client, db):
    user = User(github_id=9200, login="repo-owner", name="Owner")
    db.add(user)
    db.flush()
    db.add(GitHubAccount(user_id=user.id, access_token="gho_mock", scope="repo"))

    repo = Repository(
        user_id=user.id,
        github_id=92001,
        name="core&api",
        full_name="repo-owner/core&api",
        html_url="https://github.com/repo-owner/core-api",
        description="Core API service",
        is_private=False,
        language="Python",
        stars=15,
        default_branch="main",
    )
    db.add(repo)
    db.flush()

    now = datetime.now(timezone.utc)
    commit = Commit(
        repository_id=repo.id,
        sha="abc1234567890",
        author_login="repo-owner",
        author_name="Owner",
        message="feat: add auth handler",
        committed_at=now - timedelta(hours=2),
        additions=10,
        deletions=2,
        total_changes=12,
        files_changed_count=1,
    )
    db.add(commit)
    db.flush()
    db.add(CommitFileChange(commit_id=commit.id, repository_id=repo.id, file_path="app/auth.py", status="modified", additions=10, deletions=2, changes=12))
    db.add(Branch(repository_id=repo.id, name="main", commit_sha="abc1234567890", is_default=True, is_protected=False))
    db.add(PullRequest(repository_id=repo.id, github_id=701, number=7, title="Fix auth", author_login="repo-owner", state="closed", created_at=now - timedelta(days=2), merged_at=now - timedelta(days=1), closed_at=now - timedelta(days=1)))
    db.add(Issue(repository_id=repo.id, github_id=801, number=12, title="Auth bug", author_login="repo-owner", state="closed", created_at=now - timedelta(days=3), closed_at=now - timedelta(days=1)))
    db.add(Contributor(repository_id=repo.id, github_id=9200, login="repo-owner", contributions=10))
    db.add(Language(repository_id=repo.id, name="Python", bytes=12000))
    db.add(RepositorySyncCursor(repository_id=repo.id, default_branch="main", last_commit_sha="abc1234567890", indexed_commit_sha="rev-new", indexing_status="completed", indexed_files_count=1, indexed_chunks_count=2))

    # Add two revisions of the same file to verify revision isolation
    db.add(CodeChunk(repository_id=repo.id, commit_sha="rev-old", file_path="app/auth.py", start_line=1, end_line=2, language="python", chunk_type="function", name="old_fn", content_hash="h1", content="def old_fn():\n    return 1"))
    db.add(CodeChunk(repository_id=repo.id, commit_sha="rev-new", file_path="app/auth.py", start_line=1, end_line=2, language="python", chunk_type="function", name="verify_auth", content_hash="h2", content="def verify_auth():\n    return True"))
    db.add(CodeSymbol(repository_id=repo.id, commit_sha="rev-new", file_path="app/auth.py", name="verify_auth", kind="function", start_line=1, end_line=2))
    db.commit()

    headers = _auth(user)

    assert client.get(f"/api/v1/repositories/{repo.id}/intelligence", headers=headers).status_code == 200
    assert client.get(f"/api/v1/repositories/{repo.id}/sync-status", headers=headers).status_code == 200

    branches_resp = client.get(f"/api/v1/repositories/{repo.id}/branches", headers=headers)
    assert branches_resp.status_code == 200
    assert branches_resp.json()[0]["name"] == "main"

    commits_resp = client.get(f"/api/v1/repositories/{repo.id}/commits", headers=headers)
    assert commits_resp.status_code == 200
    assert commits_resp.json()[0]["file_changes"][0]["file_path"] == "app/auth.py"

    search_resp = client.get(f"/api/v1/repositories/{repo.id}/files/search?q=verify_auth", headers=headers)
    assert search_resp.status_code == 200
    assert search_resp.json()["total_hits"] >= 1

    content_resp = client.get(f"/api/v1/repositories/{repo.id}/files/content?path=app/auth.py&start_line=1&end_line=2", headers=headers)
    assert content_resp.status_code == 200
    assert "verify_auth" in content_resp.json()["content"]
    assert "old_fn" not in content_resp.json()["content"]

    old_content_resp = client.get(f"/api/v1/repositories/{repo.id}/files/content?path=app/auth.py&revision=rev-old", headers=headers)
    assert old_content_resp.status_code == 200
    assert "old_fn" in old_content_resp.json()["content"]

    bad_range = client.get(f"/api/v1/repositories/{repo.id}/files/content?path=app/auth.py&start_line=10&end_line=2", headers=headers)
    assert bad_range.status_code == 400

    history_resp = client.get(f"/api/v1/repositories/{repo.id}/history?path=app/auth.py", headers=headers)
    assert history_resp.status_code == 200
    assert len(history_resp.json()["commits"]) == 1

    health_resp = client.get(f"/api/v1/repositories/{repo.id}/health", headers=headers)
    assert health_resp.status_code == 200
    factors = health_resp.json()["factors"]
    for f in factors:
        assert 0 <= f["score"] <= 100

    # Analytics endpoints
    assert client.get("/api/v1/analytics/developer", headers=headers).status_code == 200
    assert client.get(f"/api/v1/analytics/repository?repository_id={repo.id}", headers=headers).status_code == 200
    assert client.get("/api/v1/analytics/team", headers=headers).status_code == 200
    assert client.get("/api/v1/analytics/history?days=30", headers=headers).status_code == 200

    # PR turnaround should handle SQLite naive datetimes safely
    turnaround = get_pr_turnaround_metrics(db, repo.id)
    assert turnaround["merged_prs_count"] == 1
    assert turnaround["average_merge_time_hours"] > 0

    # Report with special '&' in repo name and repo-scoped PDF
    pdf_resp = client.post(f"/api/v1/ai/report?repository_id={repo.id}", headers=headers)
    assert pdf_resp.status_code == 200
    assert pdf_resp.content.startswith(b"%PDF")

    # Fast sync fallback when Redis is offline (< 2s instead of 19s)
    t0 = time.time()
    with patch("app.api.routes.repositories.sync_repositories"):
        sync_resp = client.post("/api/v1/repositories/sync", headers=headers)
        assert sync_resp.status_code == 202
    assert (time.time() - t0) < 2.0

    # Trigger code indexing endpoint cleanly (no DetachedInstanceError)
    with patch("app.api.routes.repositories.index_repository_revision", new=AsyncMock(return_value={"status": "completed"})):
        idx_resp = client.post(f"/api/v1/repositories/{repo.id}/index-code", headers=headers)
        assert idx_resp.status_code == 202
        time.sleep(0.05)


@pytest.mark.asyncio
async def test_indexer_populates_embeddings(db):
    user = User(github_id=9300, login="idx-user")
    db.add(user)
    db.flush()
    repo = Repository(user_id=user.id, github_id=93001, name="idx-repo", full_name="idx-user/idx-repo", html_url="https://github.com/idx-user/idx-repo")
    db.add(repo)
    db.commit()

    with patch("app.services.code_indexer.fetch_repository_tree", new=AsyncMock(return_value=[{"type": "blob", "path": "main.py"}])), \
         patch("app.services.code_indexer.fetch_file_content", new=AsyncMock(return_value="def hello():\n    return 'world'\n")):
        res = await index_repository_revision(db, repo, "token", target_sha="sha-idx-1")
        assert res["status"] == "completed"
        assert res["indexed_chunks"] >= 1

    chunk = db.query(CodeChunk).filter(CodeChunk.repository_id == repo.id).first()
    assert chunk is not None
    assert chunk.embedding is not None
    assert len(json.loads(chunk.embedding)) > 0


def test_organization_security_and_lifecycle(client, db):
    alice = User(github_id=9401, login="org-alice")
    bob = User(github_id=9402, login="org-bob")
    eve = User(github_id=9403, login="org-eve")
    db.add_all([alice, bob, eve])
    db.flush()

    alice_repo = Repository(user_id=alice.id, github_id=94001, name="alice-priv", full_name="org-alice/alice-priv", html_url="https://github.com/org-alice/alice-priv", is_private=True)
    db.add(alice_repo)
    db.commit()

    # Eve creates her own org
    eve_org_resp = client.post("/api/v1/organizations", json={"name": "Eve Org", "slug": "eve-org"}, headers=_auth(eve))
    assert eve_org_resp.status_code == 201
    eve_org_id = eve_org_resp.json()["id"]

    # Eve MUST NOT be able to link Alice's private repository into Eve's org (IDOR prevention)
    idor_resp = client.post(f"/api/v1/organizations/{eve_org_id}/repositories/{alice_repo.id}", headers=_auth(eve))
    assert idor_resp.status_code == 404

    # Alice creates org, adds Bob as admin
    alice_org = client.post("/api/v1/organizations", json={"name": "Alice Org", "slug": "alice-org"}, headers=_auth(alice)).json()
    org_id = alice_org["id"]
    assert client.put(f"/api/v1/organizations/{org_id}", json={"name": "Alice Updated"}, headers=_auth(alice)).status_code == 200

    assert client.post(f"/api/v1/organizations/{org_id}/members", json={"login": "org-bob", "role": "admin"}, headers=_auth(alice)).status_code == 201
    assert client.get(f"/api/v1/organizations/{org_id}/members", headers=_auth(bob)).status_code == 200

    # Admin Bob MUST NOT be able to add Eve as owner or promote himself to owner
    assert client.post(f"/api/v1/organizations/{org_id}/members", json={"login": "org-eve", "role": "owner"}, headers=_auth(bob)).status_code == 403
    assert client.put(f"/api/v1/organizations/{org_id}/members/{bob.id}", json={"role": "owner"}, headers=_auth(bob)).status_code == 403

    # Alice links and unlinks her repo
    assert client.post(f"/api/v1/organizations/{org_id}/repositories/{alice_repo.id}", headers=_auth(alice)).status_code == 201
    assert client.delete(f"/api/v1/organizations/{org_id}/repositories/{alice_repo.id}", headers=_auth(alice)).status_code == 204

    # Remove Bob & delete org
    assert client.delete(f"/api/v1/organizations/{org_id}/members/{bob.id}", headers=_auth(alice)).status_code == 204
    assert client.delete(f"/api/v1/organizations/{org_id}", headers=_auth(alice)).status_code == 204
    assert client.get(f"/api/v1/organizations/{org_id}", headers=_auth(alice)).status_code == 404


def test_webhook_null_fields_and_hmac(client, db, monkeypatch):
    from app.core.config import get_settings
    user = User(github_id=9501, login="wh-owner")
    db.add(user)
    db.flush()
    repo = Repository(user_id=user.id, github_id=95001, name="wh-repo", full_name="wh-owner/wh-repo", html_url="https://github.com/wh-owner/wh-repo")
    db.add(repo)
    db.commit()

    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "topsecret")
    get_settings.cache_clear()
    try:
        payload = {
            "action": "opened",
            "repository": {"id": 95001},
            "pull_request": {
                "id": 9991,
                "number": 10,
                "title": "Ghost PR",
                "state": "open",
                "user": None,
                "base": None,
                "head": None,
            },
        }
        raw = json.dumps(payload).encode("utf-8")
        bad = client.post(
            "/api/v1/webhooks/github",
            content=raw,
            headers={"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "del-bad", "X-Hub-Signature-256": "sha256=wrong"},
        )
        assert bad.status_code == 401

        sig = "sha256=" + hmac.new(b"topsecret", raw, hashlib.sha256).hexdigest()
        good = client.post(
            "/api/v1/webhooks/github",
            content=raw,
            headers={"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "del-null-user", "X-Hub-Signature-256": sig},
        )
        assert good.status_code == 202
        assert good.json()["status"] == "processed"
    finally:
        get_settings.cache_clear()


def test_root_ws_endpoint(client, db):
    user = User(github_id=9601, login="root-ws-user")
    db.add(user)
    db.commit()
    token = create_access_token(user.id)
    with client.websocket_connect(f"/ws?token={token}") as ws:
        msg = ws.receive_json()
        assert msg["event"] == "connected"
        ws.send_text("ping")
        assert ws.receive_text() == "pong"


def test_sync_repositories_end_to_end_pipeline(client, db):
    from app.workers.tasks import sync_repositories

    user = User(github_id=9701, login="e2e-sync-user", name="Sync User")
    db.add(user)
    db.flush()
    db.add(GitHubAccount(user_id=user.id, access_token="gho_sync_token", scope="read:user repo"))
    db.commit()

    fake_repos = [
        {
            "id": 97001,
            "name": "synced-app",
            "full_name": "e2e-sync-user/synced-app",
            "html_url": "https://github.com/e2e-sync-user/synced-app",
            "description": "End-to-end sync verification repo",
            "private": False,
            "language": "Python",
            "stargazers_count": 12,
            "default_branch": "main",
            "updated_at": "2026-12-01T00:00:00Z",
        }
    ]
    fake_repo_data = {
        "metadata": {"default_branch": "main", "description": "End-to-end sync verification repo", "stargazers_count": 12},
        "branches": [{"name": "main", "commit": {"sha": "syncsha001"}, "protected": True}],
        "commits": [
            {
                "sha": "syncsha001",
                "commit": {
                    "author": {"name": "Sync User", "email": "sync@example.com", "date": "2026-12-05T12:00:00Z"},
                    "message": "feat: initial commit",
                },
                "author": {"login": "e2e-sync-user"},
                "parents": [],
                "html_url": "https://github.com/e2e-sync-user/synced-app/commit/syncsha001",
            }
        ],
        "commit_details": [
            {
                "sha": "syncsha001",
                "stats": {"additions": 10, "deletions": 0, "total": 10},
                "files": [{"filename": "app/service.py", "status": "added", "additions": 10, "deletions": 0, "changes": 10}],
            }
        ],
        "pulls": [],
        "pr_files": [],
        "reviews": [],
        "review_comments": [],
        "issues": [],
        "issue_comments": [],
        "releases": [],
        "contributors": [{"id": 9701, "login": "e2e-sync-user", "contributions": 1}],
        "languages": {"Python": 5000},
    }

    job = SyncJob(user_id=user.id, status="queued")
    db.add(job)
    db.commit()

    with patch("app.workers.tasks.fetch_repositories", new=AsyncMock(return_value=fake_repos)), \
         patch("app.workers.tasks.fetch_repository_data", new=AsyncMock(return_value=fake_repo_data)), \
         patch("app.services.code_indexer.fetch_repository_tree", new=AsyncMock(return_value=[{"type": "blob", "path": "app/service.py"}])), \
         patch("app.services.code_indexer.fetch_file_content", new=AsyncMock(return_value="def sync_handler():\n    return 'ok'\n")):
        synced_count = sync_repositories(job.id)
        assert synced_count == 1

    headers = _auth(user)
    repos = client.get("/api/v1/repositories", headers=headers).json()
    assert len(repos) == 1
    repo_id = repos[0]["id"]

    status_resp = client.get(f"/api/v1/repositories/{repo_id}/sync-status", headers=headers)
    assert status_resp.status_code == 200
    assert status_resp.json()["last_job_status"] == "completed"
    assert status_resp.json()["indexing_status"] == "completed"
    assert status_resp.json()["last_commit_sha"] == "syncsha001"

    search_resp = client.get(f"/api/v1/repositories/{repo_id}/files/search?q=sync_handler", headers=headers)
    assert search_resp.status_code == 200
    assert search_resp.json()["total_hits"] == 1

    # Sync job status polling endpoints & tenant isolation
    job_resp = client.get(f"/api/v1/repositories/sync/{job.id}", headers=headers)
    assert job_resp.status_code == 200
    job_data = job_resp.json()
    assert job_data["job_id"] == job.id
    assert job_data["status"] == "completed"
    assert job_data["progress"] == 100
    assert job_data["total_repos"] == 1
    assert job_data["processed_repos"] == 1

    latest_resp = client.get("/api/v1/repositories/sync/latest", headers=headers)
    assert latest_resp.status_code == 200
    assert latest_resp.json()["job_id"] == job.id

    other = User(github_id=9702, login="other-sync-user", name="Other")
    db.add(other)
    db.commit()
    assert client.get(f"/api/v1/repositories/sync/{job.id}", headers=_auth(other)).status_code == 404
    assert client.get("/api/v1/repositories/sync/latest", headers=_auth(other)).json()["status"] == "idle"


@pytest.mark.asyncio
async def test_indexer_batches_embeddings_and_skips_unchanged_revision(db):
    user = User(github_id=9800, login="batch-idx-user")
    db.add(user)
    db.flush()
    repo = Repository(
        user_id=user.id,
        github_id=98001,
        name="batch-repo",
        full_name="batch-idx-user/batch-repo",
        html_url="https://github.com/batch-idx-user/batch-repo",
    )
    db.add(repo)
    db.commit()

    tree = [
        {"type": "blob", "path": "app/a.py"},
        {"type": "blob", "path": "app/b.py"},
        {"type": "blob", "path": "app/binary.py"},
    ]

    async def fake_content(_tok, _full, path, ref=None):
        if path == "app/binary.py":
            return "ELF\x00\x00binary"
        return f"def fn_{path[-4]}():\n    return '{path}'\n"

    batch_calls = []

    async def spy_batch(texts):
        batch_calls.append(list(texts))
        return [[0.1, 0.2, 0.3] for _ in texts]

    with patch("app.services.code_indexer.fetch_repository_tree", new=AsyncMock(return_value=tree)), \
         patch("app.services.code_indexer.fetch_file_content", new=fake_content), \
         patch("app.services.code_indexer.embedding_service.get_embeddings_batch", side_effect=spy_batch):
        res1 = await index_repository_revision(db, repo, "tok", target_sha="sha-batch-1")
        assert res1["status"] == "completed"
        assert res1["indexed_files"] == 2
        assert len(batch_calls) == 1
        assert len(batch_calls[0]) == 2

    # Unchanged SHA when target_sha is None should skip re-indexing
    cursor = db.query(RepositorySyncCursor).filter(RepositorySyncCursor.repository_id == repo.id).one()
    cursor.last_commit_sha = "sha-batch-1"
    db.commit()

    with patch("app.services.code_indexer.fetch_repository_tree", side_effect=AssertionError("Should not re-fetch")):
        res2 = await index_repository_revision(db, repo, "tok")
        assert res2.get("skipped") is True

    # Transient empty tree during forced re-index must preserve existing chunks
    with patch("app.services.code_indexer.fetch_repository_tree", new=AsyncMock(return_value=[])):
        res3 = await index_repository_revision(db, repo, "tok", target_sha="sha-batch-1")
        assert res3["indexed_chunks"] >= 2
    assert db.query(CodeChunk).filter(CodeChunk.repository_id == repo.id, CodeChunk.commit_sha == "sha-batch-1").count() == 2
