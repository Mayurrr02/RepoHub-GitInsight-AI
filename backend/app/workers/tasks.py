import asyncio
import logging
import time
from datetime import datetime, timezone
from app.core.metrics import celery_task_duration_seconds, sync_jobs_total
from app.core.ws_manager import publish_realtime_event
from app.db.session import SessionLocal
from app.models import GitHubAccount, Notification, Repository, SyncJob
from app.services.analytics import calculate_developer_metrics, calculate_repository_metrics
from app.services.code_indexer import index_repository_revision
from app.services.github import fetch_repositories, fetch_repository_data, persist_repositories, persist_repository_data
from app.workers.celery_app import celery_app

logger = logging.getLogger("repohub.workers")


@celery_app.task(name="repositories.index_webhook_revision")
def index_webhook_revision(repository_id: int) -> bool:
    """Re-index a repository after GitHub reports a push, outside the webhook request."""
    db = SessionLocal()
    try:
        repository = db.get(Repository, repository_id)
        if not repository:
            return False
        account = db.query(GitHubAccount).filter_by(user_id=repository.user_id).first()
        if not account:
            logger.info("Skipping webhook indexing for repository_id=%s: no GitHub account", repository_id)
            return False
        asyncio.run(index_repository_revision(db, repository, account.access_token))
        db.commit()
        return True
    except Exception:
        db.rollback()
        logger.exception("Webhook code indexing failed for repository_id=%s", repository_id)
        return False
    finally:
        db.close()


def _emit_sync_progress(
    db,
    job: SyncJob,
    user_id: int,
    progress: int,
    step: str,
    processed_repos: int | None = None,
    total_repos: int | None = None,
) -> None:
    """Persist sync progress to DB for polling fallback and emit over WebSocket."""
    job.progress = progress
    job.step = step
    if processed_repos is not None:
        job.processed_repos = processed_repos
    if total_repos is not None:
        job.total_repos = total_repos
    db.commit()

    publish_realtime_event(
        event="sync_progress",
        data={
            "job_id": job.id,
            "status": "running",
            "progress": progress,
            "step": step,
            "processed_repos": job.processed_repos,
            "total_repos": job.total_repos,
        },
        user_id=user_id,
    )


@celery_app.task(name="repositories.sync")
def sync_repositories(job_id: int) -> int:
    start_time = time.time()
    db = SessionLocal()
    job = db.get(SyncJob, job_id)
    if not job:
        db.close()
        return 0

    user_id = job.user_id

    try:
        job.status = "running"
        job.started_at = datetime.now(timezone.utc)
        _emit_sync_progress(
            db,
            job,
            user_id,
            progress=10,
            step="Connecting to GitHub and fetching repository list...",
        )

        account = db.query(GitHubAccount).filter(GitHubAccount.user_id == user_id).one()
        raw_repos = asyncio.run(fetch_repositories(account.access_token))
        count = persist_repositories(db, user_id, raw_repos)

        user_repos = db.query(Repository).filter_by(user_id=user_id).all()
        repo_targets = [(r.id, r.full_name, r.name) for r in user_repos]
        total_repos = len(repo_targets)
        denom = max(1, total_repos)
        failed_repositories: list[str] = []

        _emit_sync_progress(
            db,
            job,
            user_id,
            progress=30,
            step=f"Synced {count} repositories. Ingesting full commit history, diffs, and pull requests...",
            processed_repos=0,
            total_repos=total_repos,
        )

        for idx, (repo_id, full_name, repo_name) in enumerate(repo_targets, start=1):
            start_pct = min(85, 30 + round(((idx - 1) / denom) * 55))
            _emit_sync_progress(
                db,
                job,
                user_id,
                progress=start_pct,
                step=f"Fetching ({idx}/{denom}): {repo_name}...",
                processed_repos=idx - 1,
            )

            try:
                repository = db.get(Repository, repo_id)
                if not repository:
                    continue

                repo_data = asyncio.run(fetch_repository_data(account.access_token, full_name))
                persist_repository_data(db, repository, repo_data)
                calculate_repository_metrics(db, repository)
                db.commit()

                mid_pct = min(85, 30 + round(((idx - 0.5) / denom) * 55))
                _emit_sync_progress(
                    db,
                    job,
                    user_id,
                    progress=mid_pct,
                    step=f"Indexing code ({idx}/{denom}): {repo_name}...",
                    processed_repos=idx - 1,
                )

                # Revision-aware source code indexing
                try:
                    asyncio.run(index_repository_revision(db, repository, account.access_token))
                except Exception as index_exc:
                    db.rollback()
                    logger.warning(f"Code indexing skipped or failed for {repo_name}: {index_exc}")
            except Exception as repo_exc:
                db.rollback()
                failed_repositories.append(full_name)
                logger.warning(f"Repository ingestion failed for {full_name}: {repo_exc}")

            job = db.get(SyncJob, job_id)
            if not job:
                return count

            progress_pct = min(85, 30 + round((idx / denom) * 55))
            _emit_sync_progress(
                db,
                job,
                user_id,
                progress=progress_pct,
                step=f"Indexed ({idx}/{denom}): {repo_name}...",
                processed_repos=idx,
            )

        _emit_sync_progress(
            db,
            job,
            user_id,
            progress=90,
            step="Calculating developer metrics and engineering scores...",
        )

        calculate_developer_metrics(db, user_id)
        db.commit()

        completion_message = (
            f"Synced {count} repositories; {len(failed_repositories)} failed."
            if failed_repositories
            else f"Successfully synced {count} repositories."
        )

        job.status = "partial" if failed_repositories else "completed"
        job.progress = 100
        job.step = completion_message
        job.processed_repos = total_repos
        job.error = (
            f"Failed to sync {len(failed_repositories)} of {total_repos} repositories: "
            + ", ".join(failed_repositories[:20])
            if failed_repositories
            else None
        )
        job.completed_at = datetime.now(timezone.utc)

        notification = Notification(
            user_id=user_id,
            type="sync_completed",
            message=(
                f"Synced {count} repositories; {len(failed_repositories)} failed."
                if failed_repositories
                else f"Successfully synced {count} repositories with full code intelligence."
            ),
            read=False,
        )
        db.add(notification)
        db.commit()

        sync_jobs_total.labels(status=job.status).inc()

        publish_realtime_event(
            event="sync_completed",
            data={
                "job_id": job.id,
                "status": job.status,
                "progress": 100,
                "count": count,
                "failed_count": len(failed_repositories),
                "failed_repositories": failed_repositories[:20],
                "message": completion_message,
            },
            user_id=user_id,
        )
        return count

    except Exception as exc:
        db.rollback()
        failed_job = db.get(SyncJob, job_id)
        if failed_job:
            failed_job.status = "failed"
            failed_job.progress = 100
            failed_job.step = f"Sync failed: {str(exc)}"
            failed_job.error = str(exc)
            failed_job.completed_at = datetime.now(timezone.utc)
            db.commit()

            sync_jobs_total.labels(status="failed").inc()
            publish_realtime_event(
                event="sync_failed",
                data={
                    "job_id": failed_job.id,
                    "status": "failed",
                    "progress": 100,
                    "error": str(exc),
                },
                user_id=user_id,
            )
        raise
    finally:
        celery_task_duration_seconds.labels(task_name="repositories.sync").observe(time.time() - start_time)
        db.close()
