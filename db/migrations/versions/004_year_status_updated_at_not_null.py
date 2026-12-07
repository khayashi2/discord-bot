"""Make year_statuses.updated_at NOT NULL to match the model.

Revision ID: 004_year_status_updated_at
Revises: 003_year_statuses
Create Date: 2026-12-07

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "004_year_status_updated_at"
down_revision = "003_year_statuses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The column has a now() default, so only explicitly inserted NULLs exist.
    op.execute("UPDATE year_statuses SET updated_at = now() WHERE updated_at IS NULL")
    op.alter_column(
        "year_statuses",
        "updated_at",
        existing_type=sa.DateTime(timezone=True),
        existing_server_default=sa.text("now()"),
        nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "year_statuses",
        "updated_at",
        existing_type=sa.DateTime(timezone=True),
        existing_server_default=sa.text("now()"),
        nullable=True,
    )
