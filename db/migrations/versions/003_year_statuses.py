"""Add year_statuses table for the Member Timeline.

Revision ID: 003_year_statuses
Revises: 002_member_departed_at
Create Date: 2026-12-07

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "003_year_statuses"
down_revision = "002_member_departed_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "year_statuses",
        sa.Column("member_id", sa.BigInteger(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False, autoincrement=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('active','inactive','not_relevant')",
            name="ck_year_statuses_status",
        ),
        sa.ForeignKeyConstraint(["member_id"], ["members.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("member_id", "year"),
    )


def downgrade() -> None:
    op.drop_table("year_statuses")
