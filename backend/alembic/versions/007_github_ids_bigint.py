"""Widen external GitHub identifiers to 64-bit integers.

Revision ID: 007_github_ids_bigint
Revises: 006_repository_intelligence
"""
from alembic import op
import sqlalchemy as sa

revision = "007_github_ids_bigint"
down_revision = "006_repository_intelligence"
branch_labels = None
depends_on = None


GITHUB_ID_TABLES = (
    "users",
    "repositories",
    "pull_requests",
    "issues",
    "issue_comments",
    "reviews",
    "review_comments",
    "releases",
    "contributors",
)


def upgrade():
    for table in GITHUB_ID_TABLES:
        with op.batch_alter_table(table) as batch_op:
            batch_op.alter_column(
                "github_id",
                existing_type=sa.Integer(),
                type_=sa.BigInteger(),
                existing_nullable=False,
            )


def downgrade():
    # GitHub IDs may now exceed the 32-bit range. Keep the wider columns on
    # downgrade rather than risking data loss or making existing rows invalid.
    pass
