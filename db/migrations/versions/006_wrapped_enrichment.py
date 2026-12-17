"""Add enriched message metadata, reactions, mentions, and thread parent_id.

Revision ID: 006_wrapped_enrichment
Revises: 005_tier_lists
Create Date: 2026-12-17

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "006_wrapped_enrichment"
down_revision = "005_tier_lists"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("channels", sa.Column("parent_id", sa.BigInteger(), nullable=True))

    op.add_column(
        "messages", sa.Column("reply_to_message_id", sa.BigInteger(), nullable=True)
    )
    op.add_column(
        "messages", sa.Column("reply_to_author_id", sa.BigInteger(), nullable=True)
    )
    op.add_column(
        "messages",
        sa.Column("attachment_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "messages",
        sa.Column("mention_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "messages",
        sa.Column("reaction_count", sa.Integer(), server_default="0", nullable=False),
    )

    op.create_index("ix_messages_created_at", "messages", ["created_at"])
    op.create_index("ix_messages_reaction_count", "messages", ["reaction_count"])

    op.create_table(
        "message_reactions",
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("emoji", sa.String(length=100), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("message_id", "emoji"),
    )
    op.create_index("ix_message_reactions_emoji", "message_reactions", ["emoji"])

    op.create_table(
        "message_mentions",
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("mentioned_member_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("message_id", "mentioned_member_id"),
    )
    op.create_index(
        "ix_message_mentions_mentioned_member_id",
        "message_mentions",
        ["mentioned_member_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_message_mentions_mentioned_member_id", table_name="message_mentions"
    )
    op.drop_table("message_mentions")
    op.drop_index("ix_message_reactions_emoji", table_name="message_reactions")
    op.drop_table("message_reactions")
    op.drop_index("ix_messages_reaction_count", table_name="messages")
    op.drop_index("ix_messages_created_at", table_name="messages")
    op.drop_column("messages", "reaction_count")
    op.drop_column("messages", "mention_count")
    op.drop_column("messages", "attachment_count")
    op.drop_column("messages", "reply_to_author_id")
    op.drop_column("messages", "reply_to_message_id")
    op.drop_column("channels", "parent_id")
