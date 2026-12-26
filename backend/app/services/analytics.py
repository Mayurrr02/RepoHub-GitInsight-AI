from collections import Counter
from datetime import datetime, timedelta, timezone
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.models import Commit, DeveloperMetric, Issue, Language, PullRequest, Repository, RepositoryMetric, Review, User


def _score(value: float) -> float:
    return round(max(0, min(100, value)), 1)


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def calculate_repository_metrics(db: Session, repository: Repository) -> RepositoryMetric:
    commit_dates = db.scalars(select(Commit.committed_at).where(Commit.repository_id == repository.id)).all()
    pr_merged_dates = db.scalars(select(PullRequest.merged_at).where(PullRequest.repository_id == repository.id)).all()
    issue_closed_dates = db.scalars(select(Issue.closed_at).where(Issue.repository_id == repository.id)).all()

    valid_commit_dates = [dt for dt in commit_dates if dt is not None]
    days_active = len({dt.date() for dt in valid_commit_dates})
    merge_rate = 100 * sum(merged_at is not None for merged_at in pr_merged_dates) / len(pr_merged_dates) if pr_merged_dates else 0
    issue_rate = 100 * sum(closed_at is not None for closed_at in issue_closed_dates) / len(issue_closed_dates) if issue_closed_dates else 0
    now = datetime.now(timezone.utc)
    cutoff_30d = now - timedelta(days=30)
    active_30d = sum(_to_utc(dt) >= cutoff_30d for dt in valid_commit_dates)
    activity = _score(active_30d * 4 + days_active * 1.5)
    documentation = 100 if repository.description else 35
    maintenance = _score(issue_rate * .45 + merge_rate * .35 + min(active_30d * 2, 20))
    health = _score(activity * .35 + documentation * .2 + maintenance * .25 + merge_rate * .1 + issue_rate * .1)
    metric = db.scalar(select(RepositoryMetric).where(RepositoryMetric.repository_id == repository.id))
    if not metric:
        metric = RepositoryMetric(repository_id=repository.id)
        db.add(metric)
        db.flush()

    metric.merge_rate, metric.issue_resolution_rate, metric.activity_score = round(merge_rate, 1), round(issue_rate, 1), activity
    metric.documentation_score, metric.maintenance_score, metric.health_score = documentation, maintenance, health
    metric.calculated_at = now
    return metric


def calculate_developer_metrics(db: Session, user_id: int) -> DeveloperMetric:
    commits = db.scalars(select(Commit).join(Repository).where(Repository.user_id == user_id)).all()
    user = db.get(User, user_id)
    user_login = user.login.lower() if (user and user.login) else None

    if user_login:
        own_commits = [c for c in commits if c.author_login and c.author_login.lower() == user_login]
        if not own_commits:
            own_commits = commits
    else:
        own_commits = commits

    valid_commits = [c for c in own_commits if c.committed_at is not None]
    dates = sorted({c.committed_at.date() for c in valid_commits}, reverse=True)
    streak = 0
    expected = datetime.now(timezone.utc).date()
    for day in dates:
        if day == expected or (streak == 0 and day == expected - timedelta(days=1)):
            streak += 1
            expected = day - timedelta(days=1)
        elif day < expected:
            break

    span = max(1, (datetime.now(timezone.utc).date() - dates[-1]).days + 1) if dates else 1
    reviews = []
    if user_login:
        reviews = db.scalars(
            select(Review)
            .join(PullRequest)
            .join(Repository)
            .where(
                Repository.user_id == user_id,
                func.lower(Review.reviewer_login) == user_login
            )
        ).all()

    weekend = (
        100 * sum(c.committed_at.weekday() >= 5 for c in valid_commits) / len(valid_commits)
        if valid_commits
        else 0
    )

    metric = db.scalar(select(DeveloperMetric).where(DeveloperMetric.user_id == user_id))
    if not metric:
        metric = DeveloperMetric(user_id=user_id)
        db.add(metric)
        db.flush()

    metric.commit_frequency = round(len(valid_commits) / max(1, len(dates)), 2) if dates else 0
    metric.average_commits_per_day = round(len(valid_commits) / span, 2) if valid_commits else 0
    metric.coding_streak = streak
    metric.weekend_activity = round(weekend, 1)
    metric.coding_hours = round(len(valid_commits) * 0.75, 1)
    metric.review_score = _score(len(reviews) * 8)
    metric.calculated_at = datetime.now(timezone.utc)
    return metric


def history(db: Session, user_id: int, days: int = 90) -> list[dict]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = db.execute(select(func.date(Commit.committed_at), func.count(Commit.id)).join(Repository).where(Repository.user_id == user_id, Commit.committed_at >= since).group_by(func.date(Commit.committed_at)).order_by(func.date(Commit.committed_at))).all()
    return [{"date": str(day), "commits": count} for day, count in rows]


def language_distribution(db: Session, user_id: int) -> list[dict]:
    rows = db.execute(select(Language.name, func.sum(Language.bytes)).join(Repository).where(Repository.user_id == user_id).group_by(Language.name).order_by(func.sum(Language.bytes).desc())).all()
    total = sum(row[1] for row in rows) or 1
    return [{"name": name, "bytes": size, "percent": round(size * 100 / total, 1)} for name, size in rows]




def calculate_code_churn(db: Session, repository_id: int, days: int = 30) -> dict:
    """Calculate additions, deletions, and net code churn over a time window."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    commits = db.scalars(
        select(Commit).where(Commit.repository_id == repository_id, Commit.committed_at >= since)
    ).all()

    total_additions = sum(c.additions for c in commits)
    total_deletions = sum(c.deletions for c in commits)
    net_churn = total_additions - total_deletions

    return {
        "days": days,
        "commits_analyzed": len(commits),
        "total_additions": total_additions,
        "total_deletions": total_deletions,
        "net_churn": net_churn,
    }


def get_most_modified_files(db: Session, repository_id: int, limit: int = 10) -> list[dict]:
    """Identify codebase modification hotspots (most frequently modified files)."""
    from app.models import CommitFileChange
    rows = db.execute(
        select(CommitFileChange.file_path, func.count(CommitFileChange.id).label("change_count"))
        .where(CommitFileChange.repository_id == repository_id)
        .group_by(CommitFileChange.file_path)
        .order_by(func.count(CommitFileChange.id).desc())
        .limit(limit)
    ).all()

    return [{"file_path": row[0], "change_count": row[1]} for row in rows]


def get_pr_turnaround_metrics(db: Session, repository_id: int) -> dict:
    """Analyze PR review turnaround and merge duration."""
    prs = db.scalars(
        select(PullRequest).where(PullRequest.repository_id == repository_id)
    ).all()

    merged_prs = [pr for pr in prs if pr.merged_at and pr.created_at]
    merge_hours = [
        max(0.1, (_to_utc(pr.merged_at) - _to_utc(pr.created_at)).total_seconds() / 3600.0)
        for pr in merged_prs
    ]

    avg_merge_hours = round(sum(merge_hours) / len(merge_hours), 1) if merge_hours else 0.0

    open_prs = [pr for pr in prs if pr.state == "open" and pr.created_at]
    now = datetime.now(timezone.utc)
    open_age_hours = [
        max(0.1, (now - _to_utc(pr.created_at)).total_seconds() / 3600.0)
        for pr in open_prs
    ]
    avg_open_age_hours = round(sum(open_age_hours) / len(open_age_hours), 1) if open_age_hours else 0.0

    return {
        "total_prs": len(prs),
        "merged_prs_count": len(merged_prs),
        "open_prs_count": len(open_prs),
        "average_merge_time_hours": avg_merge_hours,
        "average_open_pr_age_hours": avg_open_age_hours,
    }
