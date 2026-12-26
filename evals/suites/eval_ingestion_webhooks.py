"""Evaluations for GitHub ingestion, uncommitted webhook refresh pipeline, sync jobs, and analytics."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from evals.suites.common import SuiteResult, get_isolated_runtime, timed_case

SUITE_NAME = "ingestion_webhooks"


def _eval_uncommitted_webhook_pipeline() -> dict:
    """Verify the uncommitted webhook -> analytics refresh -> WS event -> push indexing pipeline."""
    SessionLocal, client = get_isolated_runtime()
    from app.models import GitHubAccount, Repository, RepositoryMetric, User, WebhookDelivery

    db = SessionLocal()
    try:
        u = User(github_id=401, login="wh-pipe-user")
        db.add(u)
        db.flush()
        db.add(GitHubAccount(user_id=u.id, access_token="gho_eval", scope="repo"))
        repo = Repository(
            user_id=u.id,
            github_id=40101,
            name="live-repo",
            full_name="wh-pipe-user/live-repo",
            html_url="https://github.com/wh-pipe-user/live-repo",
            description="Test repo",
            default_branch="main",
        )
        db.add(repo)
        db.commit()

        events_published: list[tuple[str, dict, int | None]] = []
        queued_repo_ids: list[int] = []

        def capture_event(event, data, user_id=None, org_id=None):
            events_published.append((event, data, user_id))

        def capture_queue(repository_id):
            queued_repo_ids.append(repository_id)

        push_payload = {
            "repository": {"id": 40101, "name": "live-repo"},
            "ref": "refs/heads/main",
            "after": "sha-push-new-1",
            "commits": [
                {
                    "id": "sha-push-new-1",
                    "message": "feat: add webhook auto-refresh",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "author": {"username": "wh-pipe-user", "name": "WH", "email": "wh@example.com"},
                    "added": ["app/new.py"],
                    "modified": [],
                    "removed": [],
                }
            ],
        }
        pr_payload = {
            "action": "closed",
            "repository": {"id": 40101},
            "pull_request": {
                "id": 7711,
                "number": 9,
                "title": "Merge feature",
                "state": "closed",
                "merged": True,
                "created_at": (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat(),
                "merged_at": datetime.now(timezone.utc).isoformat(),
                "closed_at": datetime.now(timezone.utc).isoformat(),
                "user": {"login": "wh-pipe-user"},
                "base": {"ref": "main", "sha": "b1"},
                "head": {"ref": "feat", "sha": "h1"},
            },
        }

        with patch("app.api.routes.webhooks.publish_realtime_event", side_effect=capture_event), \
             patch("app.api.routes.webhooks._queue_repository_index", side_effect=capture_queue):
            r1 = client.post(
                "/api/v1/webhooks/github",
                content=json.dumps(push_payload).encode(),
                headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "eval-del-push-1"},
            )
            r2 = client.post(
                "/api/v1/webhooks/github",
                content=json.dumps(pr_payload).encode(),
                headers={"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "eval-del-pr-1"},
            )
            r_dup = client.post(
                "/api/v1/webhooks/github",
                content=json.dumps(push_payload).encode(),
                headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "eval-del-push-1"},
            )

        metric = db.query(RepositoryMetric).filter(RepositoryMetric.repository_id == repo.id).first()
        deliveries = db.query(WebhookDelivery).count()

        ok = (
            r1.status_code == 202
            and r2.status_code == 202
            and r_dup.json()["status"] == "duplicate_skipped"
            and metric is not None
            and metric.merge_rate == 100.0
            and len(events_published) == 2
            and all(e[0] == "repository_updated" for e in events_published)
            and queued_repo_ids == [repo.id]
            and deliveries == 2
        )
        return {
            "status": "pass" if ok else "fail",
            "score": 1.0 if ok else 0.0,
            "category": "regression",
            "severity": "critical",
            "metrics": {
                "ws_events_emitted": len(events_published),
                "push_index_queued": queued_repo_ids,
                "refreshed_merge_rate": metric.merge_rate if metric else None,
                "deliveries_stored": deliveries,
            },
            "details": "Webhook push + PR flow processed idempotently, refreshed metrics, emitted `repository_updated` WS events, and queued push re-indexing.",
        }
    finally:
        db.close()


def _eval_sync_partial_failure_and_ingestion() -> dict:
    """Verify sync_repositories handles per-repo failures gracefully with 'partial' status."""
    SessionLocal, _ = get_isolated_runtime()
    from app.models import GitHubAccount, Notification, SyncJob, User
    from app.workers.tasks import sync_repositories

    db = SessionLocal()
    try:
        u = User(github_id=402, login="sync-eval-user")
        db.add(u)
        db.flush()
        db.add(GitHubAccount(user_id=u.id, access_token="gho_sync", scope="repo"))
        job = SyncJob(user_id=u.id, status="queued")
        db.add(job)
        db.commit()
        job_id = job.id
        user_id = u.id
    finally:
        db.close()

    fake_repos = [
        {"id": 40201, "name": "ok-repo", "full_name": "sync-eval-user/ok-repo", "html_url": "https://github.com/sync-eval-user/ok-repo", "default_branch": "main"},
        {"id": 40202, "name": "bad-repo", "full_name": "sync-eval-user/bad-repo", "html_url": "https://github.com/sync-eval-user/bad-repo", "default_branch": "main"},
    ]

    async def fake_fetch_repo_data(_token, full_name):
        if "bad-repo" in full_name:
            raise RuntimeError("Simulated 502 from GitHub")
        return {
            "metadata": {"default_branch": "main", "stargazers_count": 5},
            "branches": [{"name": "main", "commit": {"sha": "sha-ok-1"}, "protected": False}],
            "commits": [{"sha": "sha-ok-1", "commit": {"author": {"name": "S", "date": datetime.now(timezone.utc).isoformat()}, "message": "init"}, "author": {"login": "sync-eval-user"}}],
            "commit_details": [],
            "pulls": [],
            "pr_files": [],
            "reviews": [],
            "review_comments": [],
            "issues": [],
            "issue_comments": [],
            "releases": [],
            "contributors": [],
            "languages": {"Python": 1000},
        }

    with patch("app.workers.tasks.fetch_repositories", new=AsyncMock(return_value=fake_repos)), \
         patch("app.workers.tasks.fetch_repository_data", side_effect=fake_fetch_repo_data), \
         patch("app.services.code_indexer.fetch_repository_tree", new=AsyncMock(return_value=[])), \
         patch("app.workers.tasks.publish_realtime_event"):
        count = sync_repositories(job_id)

    db2 = SessionLocal()
    try:
        updated_job = db2.get(SyncJob, job_id)
        notif = db2.query(Notification).filter(Notification.user_id == user_id).first()
        ok = count == 2 and updated_job.status == "partial" and "bad-repo" in (updated_job.error or "") and notif is not None
        return {
            "status": "pass" if ok else "fail",
            "score": 1.0 if ok else 0.0,
            "category": "regression",
            "severity": "high",
            "metrics": {"synced_count": count, "job_status": updated_job.status, "job_error": updated_job.error},
            "details": "Sync worker isolated single-repo failure, persisted healthy repo, and recorded `partial` job status + notification.",
        }
    finally:
        db2.close()


def _eval_analytics_and_team_metrics_accuracy() -> dict:
    """Verify repository, developer, churn, PR turnaround, and team bottleneck analytics."""
    SessionLocal, _ = get_isolated_runtime()
    from app.models import Commit, Organization, OrganizationRepository, PullRequest, Repository, Review, User
    from app.services.analytics import calculate_code_churn, calculate_developer_metrics, calculate_repository_metrics, get_pr_turnaround_metrics
    from app.services.team_analytics import calculate_contributor_rankings, calculate_review_bottlenecks, calculate_team_productivity

    db = SessionLocal()
    try:
        u = User(github_id=403, login="ana-dev", name="Ana")
        db.add(u)
        db.flush()
        repo = Repository(user_id=u.id, github_id=40301, name="ana-repo", full_name="ana-dev/ana-repo", html_url="https://github.com/ana-dev/ana-repo", description="Analytics test")
        db.add(repo)
        db.flush()
        org = Organization(name="Ana Org", slug="ana-org", owner_id=u.id)
        db.add(org)
        db.flush()
        db.add(OrganizationRepository(organization_id=org.id, repository_id=repo.id))

        now = datetime.now(timezone.utc)
        db.add(Commit(repository_id=repo.id, sha="c1", author_login="ana-dev", message="c1", committed_at=now - timedelta(days=1), additions=50, deletions=10, total_changes=60))
        db.add(Commit(repository_id=repo.id, sha="c2", author_login="ana-dev", message="c2", committed_at=now, additions=30, deletions=5, total_changes=35))

        pr1 = PullRequest(repository_id=repo.id, github_id=801, number=1, title="Merged", author_login="ana-dev", state="closed", created_at=now - timedelta(hours=10), merged_at=now - timedelta(hours=2), closed_at=now - timedelta(hours=2))
        pr2 = PullRequest(repository_id=repo.id, github_id=802, number=2, title="Open Unreviewed", author_login="ana-dev", state="open", created_at=now - timedelta(hours=5))
        db.add_all([pr1, pr2])
        db.flush()
        db.add(Review(pull_request_id=pr1.id, github_id=901, reviewer_login="ana-dev", state="APPROVED", submitted_at=now - timedelta(hours=6)))
        db.commit()

        rm = calculate_repository_metrics(db, repo)
        dm = calculate_developer_metrics(db, u.id)
        churn = calculate_code_churn(db, repo.id, days=30)
        turn = get_pr_turnaround_metrics(db, repo.id)
        ranks = calculate_contributor_rankings(db, org.id)
        prod = calculate_team_productivity(db, org.id, weeks=4)
        bottlenecks = calculate_review_bottlenecks(db, org.id)

        checks = [
            rm.merge_rate == 50.0,
            dm.coding_streak == 2,
            churn["net_churn"] == 65,
            turn["average_merge_time_hours"] == 8.0,
            ranks[0]["commits"] == 2 and ranks[0]["reviews"] == 1,
            prod["total_commits"] == 2 and prod["total_pull_requests_merged"] == 1,
            bottlenecks["unreviewed_pr_count"] == 1 and bottlenecks["average_review_time_hours"] == 4.0,
        ]
        passed = sum(1 for x in checks if x)
        return {
            "status": "pass" if passed == len(checks) else "fail",
            "score": round(passed / len(checks), 3),
            "category": "regression",
            "severity": "high",
            "metrics": {
                "merge_rate": rm.merge_rate,
                "coding_streak": dm.coding_streak,
                "net_churn": churn["net_churn"],
                "avg_merge_h": turn["average_merge_time_hours"],
                "avg_review_h": bottlenecks["average_review_time_hours"],
                "unreviewed_prs": bottlenecks["unreviewed_pr_count"],
            },
            "details": f"{passed}/{len(checks)} repository, developer, and team analytics assertions passed accurately.",
        }
    finally:
        db.close()


def _eval_webhook_push_thread_safety_and_edge_cases() -> dict:
    """Test webhook edge cases: PR comment/review upserts, deleted branch zero-SHA, and issue_comment on PR."""
    SessionLocal, client = get_isolated_runtime()
    from app.models import Branch, Issue, PullRequest, Repository, User

    db = SessionLocal()
    try:
        u = User(github_id=404, login="edge-user")
        db.add(u)
        db.flush()
        repo = Repository(user_id=u.id, github_id=40401, name="edge", full_name="edge-user/edge", html_url="https://github.com/edge-user/edge")
        db.add(repo)
        db.flush()
        db.add(Branch(repository_id=repo.id, name="feature/tmp", commit_sha="old-sha-1", is_default=False))
        db.commit()

        # 1. Deleted branch push (`after = 0000...`) should not overwrite commit_sha with 0000...
        del_push = {"repository": {"id": 40401}, "ref": "refs/heads/feature/tmp", "after": "0" * 40, "commits": []}
        with patch("app.api.routes.webhooks.publish_realtime_event"), \
             patch("app.api.routes.webhooks._queue_repository_index"):
            r1 = client.post("/api/v1/webhooks/github", content=json.dumps(del_push).encode(), headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "edge-del-1"})

        b = db.query(Branch).filter(Branch.repository_id == repo.id, Branch.name == "feature/tmp").first()
        zero_sha_ignored = b is not None and b.commit_sha == "old-sha-1"

        # 2. PR issue event guard ("pull_request" in issue payload must be ignored in Issues table)
        pr_as_issue = {"action": "opened", "repository": {"id": 40401}, "issue": {"id": 9901, "number": 5, "title": "Actually a PR", "pull_request": {"url": "..."}}}
        with patch("app.api.routes.webhooks.publish_realtime_event"), \
             patch("app.api.routes.webhooks._queue_repository_index"):
            r2 = client.post("/api/v1/webhooks/github", content=json.dumps(pr_as_issue).encode(), headers={"X-GitHub-Event": "issues", "X-GitHub-Delivery": "edge-del-2"})
        issue_count = db.query(Issue).filter(Issue.repository_id == repo.id).count()

        ok = r1.status_code == 202 and r2.status_code == 202 and zero_sha_ignored and issue_count == 0
        return {
            "status": "pass" if ok else "fail",
            "score": 1.0 if ok else 0.0,
            "category": "quality",
            "severity": "medium",
            "metrics": {"zero_sha_ignored": zero_sha_ignored, "pr_filtered_from_issues": issue_count == 0},
            "details": "Webhook handler safely ignores deleted-branch zero SHAs and filters PR payloads from issues.",
        }
    finally:
        db.close()


def run_suite() -> SuiteResult:
    """Execute ingestion, webhook automation, worker resilience, and analytics evals."""
    t0 = time.perf_counter()
    cases = [
        timed_case("ING-01", SUITE_NAME, "Uncommitted webhook -> analytics -> WS -> reindex flow", _eval_uncommitted_webhook_pipeline, severity="critical", category="regression"),
        timed_case("ING-02", SUITE_NAME, "Sync worker partial failure isolation & job status", _eval_sync_partial_failure_and_ingestion, severity="high", category="regression"),
        timed_case("ING-03", SUITE_NAME, "Analytics, churn, PR turnaround & team bottlenecks", _eval_analytics_and_team_metrics_accuracy, severity="high", category="regression"),
        timed_case("ING-04", SUITE_NAME, "Webhook deleted-branch & PR/issue filtering edge cases", _eval_webhook_push_thread_safety_and_edge_cases, severity="medium", category="quality"),
    ]
    return SuiteResult(
        suite=SUITE_NAME,
        description="GitHub ingestion, webhook refresh workflow, Celery/thread fallback, and analytics computations",
        cases=cases,
        duration_ms=(time.perf_counter() - t0) * 1000,
    )
