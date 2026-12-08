"""Add tier_lists and tier_placements for the Tier List page.

Revision ID: 005_tier_lists
Revises: 004_year_status_updated_at
Create Date: 2026-12-07

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "005_tier_lists"
down_revision = "004_year_status_updated_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tier_lists",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "uq_tier_lists_lower_name",
        "tier_lists",
        [sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "tier_placements",
        sa.Column("tier_list_id", sa.Integer(), nullable=False),
        sa.Column("member_id", sa.BigInteger(), nullable=False),
        sa.Column("tier", sa.String(length=1), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "tier IN ('S','A','B','C','D','E','F')",
            name="ck_tier_placements_tier",
        ),
        sa.ForeignKeyConstraint(
            ["tier_list_id"], ["tier_lists.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["member_id"], ["members.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tier_list_id", "member_id"),
    )


def downgrade() -> None:
    op.drop_table("tier_placements")
    op.drop_index("uq_tier_lists_lower_name", table_name="tier_lists")
    op.drop_table("tier_lists")
