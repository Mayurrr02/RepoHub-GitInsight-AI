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
        db.commit()

        publish_realtime_event(
            event="sync_progress",
            data={
                "job_id": job.id,
                "status": "running",
                "progress": 10,
                "step": "Connecting to GitHub and fetching repository list...",
            },
            user_id=user_id,
        )

        account = db.query(GitHubAccount).filter(GitHubAccount.user_id == user_id).one()
        raw_repos = asyncio.run(fetch_repositories(account.access_token))
        count = persist_repositories(db, user_id, raw_repos)

        publish_realtime_event(
            event="sync_progress",
            data={
                "job_id": job.id,
                "status": "running",
                "progress": 30,
                "step": f"Synced {count} repositories. Ingesting full commit history, diffs, and pull requests...",
            },
            user_id=user_id,
        )

        user_repos = db.query(Repository).filter_by(user_id=user_id).all()
        total_repos = max(1, len(user_repos))
        failed_repositories: list[str] = []

        for idx, repository in enumerate(user_repos, start=1):
            try:
                repo_data = asyncio.run(fetch_repository_data(account.access_token, repository.full_name))
                persist_repository_data(db, repository, repo_data)
                calculate_repository_metrics(db, repository)
                db.commit()

                # Revision-aware source code indexing
                try:
                    asyncio.run(index_repository_revision(db, repository, account.access_token))
                except Exception as index_exc:
                    db.rollback()
                    logger.warning(f"Code indexing skipped or failed for {repository.name}: {index_exc}")
            except Exception as repo_exc:
                db.rollback()
                failed_repositories.append(repository.full_name)
                logger.warning(f"Repository ingestion failed for {repository.full_name}: {repo_exc}")

            progress_pct = min(85, 30 + int((idx / total_repos) * 55))
            publish_realtime_event(
                event="sync_progress",
                data={
                    "job_id": job.id,
                    "status": "running",
                    "progress": progress_pct,
                    "step": f"Indexed ({idx}/{total_repos}): {repository.name}...",
                },
                user_id=user_id,
            )

        publish_realtime_event(
            event="sync_progress",
            data={
                "job_id": job.id,
                "status": "running",
                "progress": 90,
                "step": "Calculating developer metrics and engineering scores...",
            },
            user_id=user_id,
        )

        calculate_developer_metrics(db, user_id)
        db.commit()

        job.status = "partial" if failed_repositories else "completed"
        job.error = (
            f"Failed to sync {len(failed_repositories)} of {len(user_repos)} repositories: "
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
                "message": (
                    f"Synced {count} repositories; {len(failed_repositories)} failed."
                    if failed_repositories
                    else f"Successfully synced {count} repositories."
                ),
            },
            user_id=user_id,
        )
        return count

    except Exception as exc:
        db.rollback()
        failed_job = db.get(SyncJob, job_id)
        if failed_job:
            failed_job.status = "failed"
            failed_job.error = str(exc)
            failed_job.completed_at = datetime.now(timezone.utc)
            db.commit()

            sync_jobs_total.labels(status="failed").inc()
            publish_realtime_event(
                event="sync_failed",
                data={
                    "job_id": failed_job.id,
                    "status": "failed",
                    "error": str(exc),
                },
                user_id=user_id,
            )
        raise
    finally:
        celery_task_duration_seconds.labels(task_name="repositories.sync").observe(time.time() - start_time)
        db.close()
