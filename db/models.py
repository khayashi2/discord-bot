"""SQLAlchemy ORM models for Discord analytics data."""

from datetime import datetime
from typing import Literal, get_args

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Allowed Year Status values: the single source for the model's check
# constraint, API validation and tests. Migration 003 keeps its own copy, since
# a migration must not change when the model does.
YearStatusValue = Literal["active", "inactive", "not_relevant"]
YEAR_STATUSES: tuple[str, ...] = get_args(YearStatusValue)

# Tiers of a Tier List, best first: the single source for the model's check
# constraint, API validation and the page (migration 005 keeps its own copy).
TierValue = Literal["S", "A", "B", "C", "D", "E", "F"]
TIERS: tuple[str, ...] = get_args(TierValue)


class Base(DeclarativeBase):
    """Base class for all ORM models."""

    pass


class Channel(Base):
    """Represents a Discord text channel or thread."""

    __tablename__ = "channels"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    type: Mapped[str] = mapped_column(String(50), nullable=False, default="text")
    parent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    messages: Mapped[list["Message"]] = relationship(back_populates="channel")


class Member(Base):
    """Represents a Discord user."""

    __tablename__ = "members"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(100))
    avatar_url: Mapped[str | None] = mapped_column(String(512))
    is_bot: Mapped[bool] = mapped_column(Boolean, default=False)
    joined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # NULL = Current Member; non-NULL = Departed Member. This is when the bot
    # noticed the departure, which is only approximate if it was detected at
    # startup (the member may have left while the bot was offline).
    departed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    messages: Mapped[list["Message"]] = relationship(back_populates="author")


class Message(Base):
    """Represents a single Discord message."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("channels.id"), nullable=False
    )
    author_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("members.id"), nullable=False
    )
    content: Mapped[str | None] = mapped_column(Text)
    content_length: Mapped[int] = mapped_column(Integer, default=0)
    has_attachments: Mapped[bool] = mapped_column(Boolean, default=False)
    has_embeds: Mapped[bool] = mapped_column(Boolean, default=False)
    emoji_count: Mapped[int] = mapped_column(Integer, default=0)
    reply_to_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reply_to_author_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    attachment_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    mention_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    reaction_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    channel: Mapped["Channel"] = relationship(back_populates="messages")
    author: Mapped["Member"] = relationship(back_populates="messages")
    reactions: Mapped[list["MessageReaction"]] = relationship(
        back_populates="message", cascade="all, delete-orphan", passive_deletes=True
    )
    mentions: Mapped[list["MessageMention"]] = relationship(
        back_populates="message", cascade="all, delete-orphan", passive_deletes=True
    )


class MessageReaction(Base):
    """Aggregated reaction count for one emoji on one Discord message."""

    __tablename__ = "message_reactions"

    message_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    emoji: Mapped[str] = mapped_column(String(100), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)

    message: Mapped["Message"] = relationship(back_populates="reactions")


class MessageMention(Base):
    """Records a user mention inside a Discord message."""

    __tablename__ = "message_mentions"

    message_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    mentioned_member_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )

    message: Mapped["Message"] = relationship(back_populates="mentions")


class YearStatus(Base):
    """A person's judgement of one Member's participation in one calendar year.

    A Member has at most one Year Status per year. A missing row means the
    Member is Unplaced for that year.
    """

    __tablename__ = "year_statuses"
    __table_args__ = (
        CheckConstraint(
            "status IN (" + ",".join(f"'{s}'" for s in YEAR_STATUSES) + ")",
            name="ck_year_statuses_status",
        ),
    )

    member_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("members.id", ondelete="CASCADE"), primary_key=True
    )
    year: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[str | None] = mapped_column(String(200))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class TierList(Base):
    """A named ranking of Members into Tiers (S best, F worst).

    Names are unique, ignoring case.
    """

    __tablename__ = "tier_lists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    placements: Mapped[list["TierPlacement"]] = relationship(
        back_populates="tier_list", cascade="all, delete-orphan", passive_deletes=True
    )


# Tier List names are unique regardless of case ("Funniest" == "funniest").
Index("uq_tier_lists_lower_name", func.lower(TierList.name), unique=True)


class TierPlacement(Base):
    """One Member's Tier and rank within that Tier on one Tier List.

    A Member is in at most one Tier per list; no row means Unranked. Within a
    Tier, a lower ``position`` ranks higher.
    """

    __tablename__ = "tier_placements"
    __table_args__ = (
        CheckConstraint(
            "tier IN (" + ",".join(f"'{t}'" for t in TIERS) + ")",
            name="ck_tier_placements_tier",
        ),
    )

    tier_list_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tier_lists.id", ondelete="CASCADE"), primary_key=True
    )
    member_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("members.id", ondelete="CASCADE"), primary_key=True
    )
    tier: Mapped[str] = mapped_column(String(1), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    tier_list: Mapped["TierList"] = relationship(back_populates="placements")
