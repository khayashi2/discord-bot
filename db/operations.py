"""Shared database operations for Discord message persistence.

Used by both the live listener cog and the historical backfill script
to ensure identical upsert/insert logic.
"""

import logging
import re
from collections.abc import Iterable

import discord
from sqlalchemy import (
    BigInteger,
    all_,
    any_,
    bindparam,
    delete,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import (
    Channel,
    Member,
    Message,
    MessageMention,
    MessageReaction,
    TierList,
    TierPlacement,
    YearStatus,
)

logger = logging.getLogger(__name__)

EMOJI_PATTERN = re.compile(
    r"<a?:\w+:\d+>|[\U0001f600-\U0001f64f"
    r"\U0001f300-\U0001f5ff\U0001f680-\U0001f6ff"
    r"\U0001f1e0-\U0001f1ff\U00002702-\U000027b0"
    r"\U0000fe00-\U0000fe0f\U0001f900-\U0001f9ff"
    r"\U0001fa00-\U0001fa6f\U0001fa70-\U0001faff"
    r"\U00002600-\U000026ff]+"
)


def count_emojis(text: str) -> int:
    """Count emoji occurrences in a string."""
    return len(EMOJI_PATTERN.findall(text))


def _channel_parent_id(
    channel: discord.abc.GuildChannel | discord.Thread,
) -> int | None:
    """Return parent channel ID for threads, or None for top-level channels."""
    parent_id = getattr(channel, "parent_id", None)
    if isinstance(parent_id, int) and not isinstance(parent_id, bool):
        return parent_id
    return None


async def upsert_channel(
    session: AsyncSession, channel: discord.abc.GuildChannel | discord.Thread
) -> None:
    """Insert or update a channel or thread record."""
    parent_id = _channel_parent_id(channel)
    stmt = (
        pg_insert(Channel)
        .values(
            id=channel.id,
            name=channel.name,
            type=str(channel.type),
            parent_id=parent_id,
            created_at=channel.created_at,
        )
        .on_conflict_do_update(
            index_elements=[Channel.id],
            set_=dict(
                name=channel.name,
                type=str(channel.type),
                parent_id=parent_id,
            ),
        )
    )
    await session.execute(stmt)


async def upsert_member(
    session: AsyncSession, author: discord.Member | discord.User
) -> None:
    """Insert or update a member record.

    A ``discord.Member`` author is currently in the server, so ``departed_at``
    is cleared (covers rejoins). A ``discord.User`` carries no server
    membership info, so ``departed_at`` and an existing ``joined_at`` are left
    untouched.
    """
    member = author if isinstance(author, discord.Member) else None
    avatar_url = str(author.avatar.url) if author.avatar else None
    stmt = pg_insert(Member).values(
        id=author.id,
        username=author.name,
        display_name=author.display_name,
        avatar_url=avatar_url,
        is_bot=author.bot,
        joined_at=member.joined_at if member else None,
    )
    update_set = dict(
        username=author.name,
        display_name=author.display_name,
        avatar_url=avatar_url,
        joined_at=func.coalesce(stmt.excluded.joined_at, Member.joined_at),
    )
    if member is not None:
        update_set["departed_at"] = None
    stmt = stmt.on_conflict_do_update(index_elements=[Member.id], set_=update_set)
    await session.execute(stmt)


async def mark_departed(session: AsyncSession, member_id: int) -> None:
    """Mark a member as departed, keeping the original time if already set."""
    stmt = (
        update(Member)
        .where(Member.id == member_id, Member.departed_at.is_(None))
        .values(departed_at=func.now())
    )
    await session.execute(stmt)


# asyncpg allows at most 32767 bind parameters per statement; 1000 rows of
# 7 columns stays well under that.
ROSTER_CHUNK_SIZE = 1000


async def sync_roster(
    session: AsyncSession, members: Iterable[discord.Member]
) -> tuple[int, int]:
    """Make the members table match the server's current roster.

    Upserts every human in ``members`` (clearing ``departed_at``) and marks
    any recorded human who is not in the roster as departed. Does not commit.

    Returns ``(synced_count, departed_count)``.
    """
    humans = [m for m in members if not m.bot]
    if not humans:
        # An empty roster almost certainly means a failed fetch; marking
        # everyone departed would wipe out the whole server's membership.
        logger.warning("Roster is empty; skipping sync to avoid marking all departed")
        return 0, 0

    for i in range(0, len(humans), ROSTER_CHUNK_SIZE):
        chunk = humans[i : i + ROSTER_CHUNK_SIZE]
        stmt = pg_insert(Member).values(
            [
                dict(
                    id=m.id,
                    username=m.name,
                    display_name=m.display_name,
                    avatar_url=str(m.avatar.url) if m.avatar else None,
                    is_bot=False,
                    joined_at=m.joined_at,
                    departed_at=None,
                )
                for m in chunk
            ]
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[Member.id],
            set_=dict(
                username=stmt.excluded.username,
                display_name=stmt.excluded.display_name,
                avatar_url=stmt.excluded.avatar_url,
                joined_at=func.coalesce(stmt.excluded.joined_at, Member.joined_at),
                departed_at=None,
            ),
        )
        await session.execute(stmt)

    roster_ids = bindparam(
        "roster_ids", [m.id for m in humans], type_=ARRAY(BigInteger)
    )
    depart_stmt = (
        update(Member)
        .where(
            Member.departed_at.is_(None),
            Member.is_bot.is_(False),
            Member.id != all_(roster_ids),
        )
        .values(departed_at=func.now())
        .returning(Member.id)
    )
    result = await session.execute(depart_stmt)
    departed_count = len(result.all())
    logger.info("Roster sync: %d synced, %d departed", len(humans), departed_count)
    return len(humans), departed_count


async def set_year_status(
    session: AsyncSession,
    member_id: int,
    year: int,
    status: str,
    note: str | None,
) -> None:
    """Set a Member's Year Status for one year, replacing any existing one.

    Does not commit.
    """
    stmt = pg_insert(YearStatus).values(
        member_id=member_id, year=year, status=status, note=note
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[YearStatus.member_id, YearStatus.year],
        set_=dict(status=status, note=note, updated_at=func.now()),
    )
    await session.execute(stmt)


async def clear_year_status(session: AsyncSession, member_id: int, year: int) -> None:
    """Remove a Member's Year Status for one year (back to Unplaced).

    Does not commit.
    """
    await session.execute(
        delete(YearStatus).where(
            YearStatus.member_id == member_id, YearStatus.year == year
        )
    )


async def create_tier_list(session: AsyncSession, name: str) -> int:
    """Create an empty Tier List and return its ID.

    Raises IntegrityError if the name is taken (ignoring case). Does not commit.
    """
    result = await session.execute(
        pg_insert(TierList).values(name=name).returning(TierList.id)
    )
    return result.scalar_one()


async def rename_tier_list(session: AsyncSession, list_id: int, name: str) -> bool:
    """Rename a Tier List; return False if it does not exist.

    Raises IntegrityError if the name is taken (ignoring case). Does not commit.
    """
    result = await session.execute(
        update(TierList)
        .where(TierList.id == list_id)
        .values(name=name)
        .returning(TierList.id)
    )
    return result.first() is not None


async def delete_tier_list(session: AsyncSession, list_id: int) -> None:
    """Delete a Tier List and its placements (idempotent). Does not commit."""
    await session.execute(delete(TierList).where(TierList.id == list_id))


async def count_rankable_members(session: AsyncSession, member_ids: list[int]) -> int:
    """Count how many of ``member_ids`` are human Members (bots can't be ranked)."""
    ids = bindparam("member_ids", member_ids, type_=ARRAY(BigInteger))
    return await session.scalar(
        select(func.count())
        .select_from(Member)
        .where(Member.id == any_(ids), Member.is_bot.is_(False))
    )


async def replace_tier_placements(
    session: AsyncSession, list_id: int, tiers: dict[str, list[int]]
) -> None:
    """Replace every placement on a Tier List with ``tiers``.

    ``tiers`` maps a Tier to its Member IDs, best-ranked first. Members not
    listed become Unranked. Does not commit.
    """
    await session.execute(
        delete(TierPlacement).where(TierPlacement.tier_list_id == list_id)
    )
    rows = [
        dict(tier_list_id=list_id, member_id=member_id, tier=tier, position=position)
        for tier, member_ids in tiers.items()
        for position, member_id in enumerate(member_ids)
    ]
    if rows:
        await session.execute(pg_insert(TierPlacement).values(rows))


def _extract_reply_info(message: discord.Message) -> tuple[int | None, int | None]:
    """Return (reply_to_message_id, reply_to_author_id) for a Discord message."""
    ref = getattr(message, "reference", None)
    if ref is None:
        return None, None
    msg_id = getattr(ref, "message_id", None)
    if not isinstance(msg_id, int) or isinstance(msg_id, bool):
        return None, None
    author_id: int | None = None
    resolved = getattr(ref, "resolved", None)
    if resolved is not None:
        resolved_author = getattr(resolved, "author", None)
        raw_author_id = getattr(resolved_author, "id", None)
        if isinstance(raw_author_id, int) and not isinstance(raw_author_id, bool):
            author_id = raw_author_id
    return msg_id, author_id


def _extract_reactions(message: discord.Message) -> list[tuple[str, int]]:
    """Return aggregated (emoji, count) pairs from a Discord message."""
    raw = getattr(message, "reactions", None)
    if not isinstance(raw, (list, tuple)):
        return []
    totals: dict[str, int] = {}
    for reaction in raw:
        count = getattr(reaction, "count", None)
        emoji = getattr(reaction, "emoji", None)
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            continue
        if emoji is None:
            continue
        emoji_str = str(emoji)[:100]
        if emoji_str:
            totals[emoji_str] = totals.get(emoji_str, 0) + count
    return list(totals.items())


def _extract_mention_ids(message: discord.Message) -> list[int]:
    """Return unique non-bot mentioned user IDs from a Discord message."""
    raw = getattr(message, "mentions", None)
    if not isinstance(raw, (list, tuple)):
        return []
    ids: list[int] = []
    seen: set[int] = set()
    for user in raw:
        uid = getattr(user, "id", None)
        is_bot = getattr(user, "bot", False)
        if (
            isinstance(uid, int)
            and not isinstance(uid, bool)
            and not (isinstance(is_bot, bool) and is_bot)
            and uid not in seen
        ):
            seen.add(uid)
            ids.append(uid)
    return ids


async def insert_message(session: AsyncSession, message: discord.Message) -> None:
    """Insert or enrich a message record, along with its reactions and mentions."""
    content = message.content or ""
    emoji_count = count_emojis(content)
    attachments = (
        message.attachments if isinstance(message.attachments, (list, tuple)) else []
    )
    embeds = message.embeds if isinstance(message.embeds, (list, tuple)) else []
    reply_to_message_id, reply_to_author_id = _extract_reply_info(message)
    reactions = _extract_reactions(message)
    mention_ids = _extract_mention_ids(message)
    reaction_count = sum(c for _, c in reactions)

    stmt = pg_insert(Message).values(
        id=message.id,
        channel_id=message.channel.id,
        author_id=message.author.id,
        content=content,
        content_length=len(content),
        has_attachments=len(attachments) > 0,
        has_embeds=len(embeds) > 0,
        emoji_count=emoji_count,
        reply_to_message_id=reply_to_message_id,
        reply_to_author_id=reply_to_author_id,
        attachment_count=len(attachments),
        mention_count=len(mention_ids),
        reaction_count=reaction_count,
        created_at=message.created_at,
        edited_at=message.edited_at,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Message.id],
        set_=dict(
            content=stmt.excluded.content,
            content_length=stmt.excluded.content_length,
            has_attachments=stmt.excluded.has_attachments,
            has_embeds=stmt.excluded.has_embeds,
            emoji_count=stmt.excluded.emoji_count,
            reply_to_message_id=func.coalesce(
                stmt.excluded.reply_to_message_id, Message.reply_to_message_id
            ),
            reply_to_author_id=func.coalesce(
                stmt.excluded.reply_to_author_id, Message.reply_to_author_id
            ),
            attachment_count=stmt.excluded.attachment_count,
            mention_count=stmt.excluded.mention_count,
            reaction_count=stmt.excluded.reaction_count,
            edited_at=func.coalesce(stmt.excluded.edited_at, Message.edited_at),
        ),
    )
    await session.execute(stmt)

    if reactions:
        await session.execute(
            delete(MessageReaction).where(MessageReaction.message_id == message.id)
        )
        await session.execute(
            pg_insert(MessageReaction).values(
                [
                    dict(message_id=message.id, emoji=emoji, count=count)
                    for emoji, count in reactions
                ]
            )
        )

    if mention_ids:
        await session.execute(
            delete(MessageMention).where(MessageMention.message_id == message.id)
        )
        await session.execute(
            pg_insert(MessageMention).values(
                [
                    dict(message_id=message.id, mentioned_member_id=uid)
                    for uid in mention_ids
                ]
            )
        )

    logger.debug("Stored message %s from %s", message.id, message.author)


async def backfill_reply_authors(session: AsyncSession) -> int:
    """Resolve missing ``reply_to_author_id`` values from stored parent messages."""
    result = await session.execute(
        text(
            """
            UPDATE messages m
            SET reply_to_author_id = parent.author_id
            FROM messages parent
            WHERE m.reply_to_message_id = parent.id
              AND m.reply_to_author_id IS NULL
            """
        )
    )
    return result.rowcount or 0


async def adjust_message_reaction(
    session: AsyncSession, message_id: int, emoji: str, delta: int
) -> None:
    """Increment or decrement a reaction count for an already-stored message."""
    if delta == 0:
        return
    exists = await session.scalar(select(Message.id).where(Message.id == message_id))
    if exists is None:
        return

    emoji_key = emoji[:100]
    if delta > 0:
        stmt = (
            pg_insert(MessageReaction)
            .values(message_id=message_id, emoji=emoji_key, count=delta)
            .on_conflict_do_update(
                index_elements=[MessageReaction.message_id, MessageReaction.emoji],
                set_=dict(count=MessageReaction.count + delta),
            )
        )
        await session.execute(stmt)
    else:
        current = await session.scalar(
            select(MessageReaction.count).where(
                MessageReaction.message_id == message_id,
                MessageReaction.emoji == emoji_key,
            )
        )
        if current is None:
            return
        new_count = current + delta
        if new_count <= 0:
            await session.execute(
                delete(MessageReaction).where(
                    MessageReaction.message_id == message_id,
                    MessageReaction.emoji == emoji_key,
                )
            )
        else:
            await session.execute(
                update(MessageReaction)
                .where(
                    MessageReaction.message_id == message_id,
                    MessageReaction.emoji == emoji_key,
                )
                .values(count=new_count)
            )

    total = await session.scalar(
        select(func.coalesce(func.sum(MessageReaction.count), 0)).where(
            MessageReaction.message_id == message_id
        )
    )
    await session.execute(
        update(Message)
        .where(Message.id == message_id)
        .values(reaction_count=total or 0)
    )
