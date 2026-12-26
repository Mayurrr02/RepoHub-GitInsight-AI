"""Add progress and step tracking columns to sync_jobs.

Revision ID: 008_sync_job_progress
Revises: 007_github_ids_bigint
"""
from alembic import op
import sqlalchemy as sa

revision = "008_sync_job_progress"
down_revision = "007_github_ids_bigint"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("sync_jobs") as batch_op:
        batch_op.add_column(sa.Column("progress", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("step", sa.String(512), nullable=True))
        batch_op.add_column(sa.Column("total_repos", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("processed_repos", sa.Integer(), server_default="0", nullable=False))


def downgrade():
    with op.batch_alter_table("sync_jobs") as batch_op:
        batch_op.drop_column("processed_repos")
        batch_op.drop_column("total_repos")
        batch_op.drop_column("step")
        batch_op.drop_column("progress")
