"""Analytics queries for the Discord dashboard.

Each function takes an AsyncSession and returns plain dicts/lists
ready for JSON serialization in Jinja2 templates.
"""

import re
from collections import Counter
from datetime import UTC, datetime, timedelta

import discord.utils
from sqlalchemy import exists, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from db.models import (
    TIERS,
    Channel,
    Member,
    Message,
    TierList,
    TierPlacement,
    YearStatus,
)

# Simple keyword sets for sentiment analysis
POSITIVE_WORDS = frozenset(
    "good great awesome nice love happy thanks cool amazing wonderful "
    "excellent fantastic beautiful perfect brilliant fun glad excited "
    "appreciate helpful kind yes please welcome congrats".split()
)
NEGATIVE_WORDS = frozenset(
    "bad hate awful terrible sad angry annoyed stupid boring ugly "
    "worst sucks horrible wrong fail broken useless disappointed "
    "frustrated sorry unfortunately never".split()
)

# Common English stopwords to filter from top-words results
STOPWORDS = frozenset(
    "the be to of and a in that have i it for not on with he as you do at "
    "this but his by from they we say her she or an will my one all would "
    "there their what so up out if about who get which go me when make can "
    "like time no just him know take people into year your good some could "
    "them see other than then now look only come its over think also back "
    "after use two how our work first well way even new want because any "
    "these give day most us is was are been has had did got would im dont "
    "thats really right yeah just like lol lmao".split()
)

EMOJI_PATTERN = re.compile(
    r"<a?:\w+:\d+>|[\U0001f600-\U0001f64f"
    r"\U0001f300-\U0001f5ff\U0001f680-\U0001f6ff"
    r"\U0001f1e0-\U0001f1ff\U00002702-\U000027b0"
    r"\U0000fe00-\U0000fe0f\U0001f900-\U0001f9ff"
    r"\U0001fa00-\U0001fa6f\U0001fa70-\U0001faff"
    r"\U00002600-\U000026ff]+"
)

WORD_PATTERN = re.compile(r"[a-zA-Z]{3,}")

# Pattern to strip URLs before word extraction
URL_PATTERN = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)

# File extensions and domain suffixes to filter from word counts
FILTERED_WORDS = frozenset(
    "txt gif jpg jpeg png mp4 mp3 pdf doc docx zip rar webp webm mov avi wav "
    "com org net edu gov io dev co uk us ca http https www".split()
)


def _clean_content(text: str) -> str:
    """Strip URLs from text before word extraction."""
    return URL_PATTERN.sub("", text)


def _is_filtered_word(word: str) -> bool:
    """Check if a word should be excluded from analytics."""
    return word in STOPWORDS or word in FILTERED_WORDS


def _extract_ngrams(text: str, min_n: int = 2, max_n: int = 4) -> list[str]:
    """Extract n-grams (2-4 words) from cleaned text.

    Filters out n-grams where more than half the words are stopwords,
    keeping meaningful phrases like "skill issue" or "no cap" while
    discarding noise like "and then". Note that WORD_PATTERN requires
    3+ chars, so short stopwords like "of" are never extracted.
    """
    cleaned = _clean_content(text.lower())
    words = WORD_PATTERN.findall(cleaned)
    words = [w for w in words if w not in FILTERED_WORDS]

    ngrams: list[str] = []
    for n in range(min_n, max_n + 1):
        for i in range(len(words) - n + 1):
            gram = words[i : i + n]
            if sum(1 for w in gram if w in STOPWORDS) / n > 0.5:
                continue
            ngrams.append(" ".join(gram))
    return ngrams


def cutoff_from_range(range_key: str | None) -> datetime | None:
    """Convert a range key like '7d', '30d', '90d' to a cutoff datetime."""
    if not range_key:
        return None
    days_map = {"7d": 7, "30d": 30, "90d": 90}
    days = days_map.get(range_key)
    if days is None:
        return None
    return datetime.now(UTC) - timedelta(days=days)


async def get_overview(session: AsyncSession, after: datetime | None = None) -> dict:
    """Return high-level server stats in a single query."""
    today_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)

    msg_filter = select(func.count()).select_from(Message)
    if after:
        msg_filter = msg_filter.where(Message.created_at >= after)
    total_msgs = msg_filter.scalar_subquery().label("total_messages")

    total_members = (
        select(func.count())
        .select_from(Member)
        .where(Member.is_bot.is_(False), Member.departed_at.is_(None))
        .scalar_subquery()
        .label("total_members")
    )
    total_channels = (
        select(func.count())
        .select_from(Channel)
        .scalar_subquery()
        .label("total_channels")
    )

    today_cutoff = after if (after and after > today_start) else today_start
    today_filter = (
        select(func.count())
        .select_from(Message)
        .where(Message.created_at >= today_cutoff)
    )
    msgs_today = today_filter.scalar_subquery().label("messages_today")

    stmt = select(total_msgs, total_members, total_channels, msgs_today)
    row = (await session.execute(stmt)).one()

    return {
        "total_messages": row.total_messages or 0,
        "total_members": row.total_members or 0,
        "total_channels": row.total_channels or 0,
        "messages_today": row.messages_today or 0,
    }


async def get_top_users(
    session: AsyncSession, limit: int = 10, after: datetime | None = None
) -> list[dict]:
    """Return the most active users by message count."""
    stmt = (
        select(
            Member.username,
            Member.display_name,
            Member.avatar_url,
            func.count().label("count"),
        )
        .join(Message, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False))
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = (
        stmt
        # GROUP BY primary key; other Member columns are functionally dependent
        .group_by(Member.id)
        .order_by(literal_column("count").desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [
        {
            "username": r.username,
            "display_name": r.display_name or r.username,
            "avatar_url": r.avatar_url,
            "count": r.count,
        }
        for r in rows
    ]


async def get_activity_over_time(
    session: AsyncSession, days: int = 30, after: datetime | None = None
) -> list[dict]:
    """Return daily message counts for the last N days, including zero-activity days."""
    now = datetime.now(UTC)
    cutoff = after if after else now - timedelta(days=days)
    day_col = func.date_trunc("day", Message.created_at).label("day")
    stmt = (
        select(day_col, func.count().label("count"))
        .where(Message.created_at >= cutoff)
        .group_by(day_col)
        .order_by(day_col)
    )
    range_days = (now - cutoff).days
    rows = (await session.execute(stmt)).all()

    # Build a lookup and fill in days with zero messages
    counts_by_day = {r.day.strftime("%Y-%m-%d"): r.count for r in rows}
    result = []
    for i in range(range_days + 1):
        day_str = (cutoff + timedelta(days=i)).strftime("%Y-%m-%d")
        result.append({"day": day_str, "count": counts_by_day.get(day_str, 0)})
    return result


async def get_top_words(
    session: AsyncSession, limit: int = 20, after: datetime | None = None
) -> list[dict]:
    """Return the most frequently used words across recent messages.

    NOTE: Word counting is done in Python over the 5,000 most recent messages.
    At high volume, consider moving this to a materialized view or PostgreSQL
    full-text search aggregation.
    """
    stmt = select(Message.content).where(Message.content.isnot(None))
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(5000)
    rows = (await session.execute(stmt)).scalars().all()

    counter: Counter[str] = Counter()
    for content in rows:
        cleaned = _clean_content(content.lower())
        words = WORD_PATTERN.findall(cleaned)
        counter.update(w for w in words if not _is_filtered_word(w))

    return [
        {"word": word, "count": count} for word, count in counter.most_common(limit)
    ]


async def get_emoji_stats(session: AsyncSession, after: datetime | None = None) -> dict:
    """Return emoji usage statistics."""
    total_q = select(func.coalesce(func.sum(Message.emoji_count), 0))
    count_q = select(func.count()).select_from(Message).where(Message.emoji_count > 0)
    if after:
        total_q = total_q.where(Message.created_at >= after)
        count_q = count_q.where(Message.created_at >= after)
    total_emoji = await session.scalar(total_q)
    msgs_with_emoji = await session.scalar(count_q)

    # Extract top individual emoji from recent messages.
    # NOTE: Emoji extraction is done in Python over 2,000 rows. At high
    # volume, consider caching or a materialized view.
    stmt = (
        select(Message.content)
        .where(Message.emoji_count > 0)
        .order_by(Message.created_at.desc())
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.limit(2000)
    rows = (await session.execute(stmt)).scalars().all()

    emoji_counter: Counter[str] = Counter()
    for content in rows:
        emoji_counter.update(EMOJI_PATTERN.findall(content))

    top_emoji = [
        {"emoji": emoji, "count": count}
        for emoji, count in emoji_counter.most_common(10)
    ]

    return {
        "total_emoji": total_emoji or 0,
        "msgs_with_emoji": msgs_with_emoji or 0,
        "top_emoji": top_emoji,
    }


async def get_all_members(session: AsyncSession) -> list[dict]:
    """Return non-bot members who have posted, sorted by display name.

    Includes Departed Members (flagged via ``departed``); excludes lurkers.
    """
    stmt = (
        select(
            Member.id,
            Member.username,
            Member.display_name,
            Member.avatar_url,
            Member.departed_at,
        )
        .where(
            Member.is_bot.is_(False),
            exists().where(Message.author_id == Member.id),
        )
        .order_by(func.coalesce(Member.display_name, Member.username))
    )
    rows = (await session.execute(stmt)).all()
    return [
        {
            "id": r.id,
            "username": r.username,
            "display_name": r.display_name or r.username,
            "avatar_url": r.avatar_url,
            "departed": r.departed_at is not None,
        }
        for r in rows
    ]


async def get_user_top_words(
    session: AsyncSession,
    member_id: int,
    limit: int = 10,
    after: datetime | None = None,
) -> list[dict]:
    """Return the most frequently used words for a specific user."""
    stmt = select(Message.content).where(
        Message.author_id == member_id, Message.content.isnot(None)
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(5000)
    rows = (await session.execute(stmt)).scalars().all()

    counter: Counter[str] = Counter()
    for content in rows:
        cleaned = _clean_content(content.lower())
        words = WORD_PATTERN.findall(cleaned)
        counter.update(w for w in words if not _is_filtered_word(w))

    return [
        {"word": word, "count": count} for word, count in counter.most_common(limit)
    ]


async def get_user_message_count(
    session: AsyncSession, member_id: int, after: datetime | None = None
) -> int:
    """Return the total message count for a specific user."""
    stmt = (
        select(func.count()).select_from(Message).where(Message.author_id == member_id)
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    result = await session.scalar(stmt)
    return result or 0


async def get_profanity_leaderboard(
    session: AsyncSession, limit: int = 10, after: datetime | None = None
) -> list[dict]:
    """Return the top users by profanity usage in recent messages."""

    profanity_words = settings.load_profanity_words()
    if not profanity_words:
        return []

    stmt = (
        select(Message.author_id, Message.content)
        .join(Member, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False), Message.content.isnot(None))
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(10000)
    rows = (await session.execute(stmt)).all()

    counter: Counter[int] = Counter()
    for row in rows:
        cleaned = _clean_content(row.content.lower())
        words = WORD_PATTERN.findall(cleaned)
        count = sum(1 for w in words if w in profanity_words)
        if count:
            counter[row.author_id] += count

    if not counter:
        return []

    # Fetch display names for the top offenders
    top_ids = [author_id for author_id, _ in counter.most_common(limit)]
    member_stmt = select(
        Member.id, Member.display_name, Member.username, Member.avatar_url
    ).where(Member.id.in_(top_ids))
    member_rows = (await session.execute(member_stmt)).all()
    member_map = {
        r.id: {"display_name": r.display_name or r.username, "avatar_url": r.avatar_url}
        for r in member_rows
    }

    return [
        {
            "display_name": member_map[author_id]["display_name"],
            "avatar_url": member_map[author_id]["avatar_url"],
            "count": count,
        }
        for author_id, count in counter.most_common(limit)
        if author_id in member_map
    ]


async def get_user_activity_over_time(
    session: AsyncSession,
    member_id: int,
    days: int = 30,
    after: datetime | None = None,
) -> list[dict]:
    """Return daily message counts for a specific user over a time range."""
    now = datetime.now(UTC)
    cutoff = after if after else now - timedelta(days=days)
    range_days = (now - cutoff).days
    day_col = func.date_trunc("day", Message.created_at).label("day")
    stmt = (
        select(day_col, func.count().label("count"))
        .where(Message.author_id == member_id, Message.created_at >= cutoff)
        .group_by(day_col)
        .order_by(day_col)
    )
    rows = (await session.execute(stmt)).all()

    counts_by_day = {r.day.strftime("%Y-%m-%d"): r.count for r in rows}
    result = []
    for i in range(range_days + 1):
        day_str = (cutoff + timedelta(days=i)).strftime("%Y-%m-%d")
        result.append({"day": day_str, "count": counts_by_day.get(day_str, 0)})
    return result


async def get_user_top_profanity_words(
    session: AsyncSession,
    member_id: int,
    limit: int = 5,
    after: datetime | None = None,
) -> list[dict]:
    """Return the most frequently used profanity words for a specific user."""
    profanity_words = settings.load_profanity_words()
    if not profanity_words:
        return []

    stmt = select(Message.content).where(
        Message.author_id == member_id, Message.content.isnot(None)
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(5000)
    rows = (await session.execute(stmt)).scalars().all()

    counter: Counter[str] = Counter()
    for content in rows:
        cleaned = _clean_content(content.lower())
        words = WORD_PATTERN.findall(cleaned)
        counter.update(w for w in words if w in profanity_words)

    return [
        {"word": word, "count": count} for word, count in counter.most_common(limit)
    ]


async def get_user_peak_hours(
    session: AsyncSession, member_id: int, after: datetime | None = None
) -> list[dict]:
    """Return message counts by hour of day for a user (Pacific Time)."""
    pacific_time = func.timezone("US/Pacific", Message.created_at)
    hour_col = func.extract("hour", pacific_time).label("hour")
    stmt = select(hour_col, func.count().label("count")).where(
        Message.author_id == member_id
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.group_by(hour_col)
    rows = (await session.execute(stmt)).all()

    if not rows:
        return []

    counts_by_hour = {int(r.hour): r.count for r in rows}
    return [{"hour": h, "count": counts_by_hour.get(h, 0)} for h in range(24)]


async def get_user_vocabulary_diversity(
    session: AsyncSession, member_id: int, after: datetime | None = None
) -> dict:
    """Return vocabulary diversity (type-token ratio) for a specific user."""
    stmt = select(Message.content).where(
        Message.author_id == member_id, Message.content.isnot(None)
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(5000)
    rows = (await session.execute(stmt)).scalars().all()

    all_words: list[str] = []
    for content in rows:
        cleaned = _clean_content(content.lower())
        words = WORD_PATTERN.findall(cleaned)
        all_words.extend(w for w in words if not _is_filtered_word(w))

    if len(all_words) < 10:
        return {"ttr": 0, "unique_words": 0, "total_words": 0}

    unique = len(set(all_words))
    total = len(all_words)
    return {
        "ttr": round(unique / total, 3),
        "unique_words": unique,
        "total_words": total,
    }


async def get_user_emoji_stats(
    session: AsyncSession, member_id: int, after: datetime | None = None
) -> dict:
    """Return emoji usage statistics for a specific user."""
    total_stmt = select(func.coalesce(func.sum(Message.emoji_count), 0)).where(
        Message.author_id == member_id
    )
    if after:
        total_stmt = total_stmt.where(Message.created_at >= after)
    total_emoji = await session.scalar(total_stmt)

    msgs_stmt = (
        select(func.count())
        .select_from(Message)
        .where(Message.author_id == member_id, Message.emoji_count > 0)
    )
    if after:
        msgs_stmt = msgs_stmt.where(Message.created_at >= after)
    msgs_with_emoji = await session.scalar(msgs_stmt)

    stmt = select(Message.content).where(
        Message.author_id == member_id,
        Message.emoji_count > 0,
        Message.content.isnot(None),
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(2000)
    rows = (await session.execute(stmt)).scalars().all()

    emoji_counter: Counter[str] = Counter()
    for content in rows:
        emoji_counter.update(EMOJI_PATTERN.findall(content))

    return {
        "total_emoji": total_emoji or 0,
        "msgs_with_emoji": msgs_with_emoji or 0,
        "top_emoji": [
            {"emoji": emoji, "count": count}
            for emoji, count in emoji_counter.most_common(10)
        ],
    }


async def get_activity_heatmap(
    session: AsyncSession, after: datetime | None = None
) -> list[dict]:
    """Return message counts grouped by day-of-week and hour for a heatmap.

    PostgreSQL EXTRACT(dow) returns 0=Sunday through 6=Saturday.
    """
    pacific_time = func.timezone("US/Pacific", Message.created_at)
    dow_col = func.extract("dow", pacific_time).label("dow")
    hour_col = func.extract("hour", pacific_time).label("hour")
    stmt = select(dow_col, hour_col, func.count().label("count"))
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.group_by(dow_col, hour_col)
    rows = (await session.execute(stmt)).all()
    return [{"dow": int(r.dow), "hour": int(r.hour), "count": r.count} for r in rows]


async def get_peak_hours(
    session: AsyncSession, after: datetime | None = None
) -> list[dict]:
    """Return message counts grouped by hour of day (0-23) in Pacific Time."""
    pacific_time = func.timezone("US/Pacific", Message.created_at)
    hour_col = func.extract("hour", pacific_time).label("hour")
    stmt = select(hour_col, func.count().label("count"))
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.group_by(hour_col)
    rows = (await session.execute(stmt)).all()

    if not rows:
        return []

    counts_by_hour = {int(r.hour): r.count for r in rows}
    return [{"hour": h, "count": counts_by_hour.get(h, 0)} for h in range(24)]


async def get_reaction_time_kings(
    session: AsyncSession, limit: int = 10, after: datetime | None = None
) -> list[dict]:
    """Return fastest average responders based on consecutive messages.

    Uses the same consecutive-message pairing logic as get_conversation_flow:
    two messages in the same channel from different authors within 5 minutes.

    NOTE: Results are approximate for servers with >10,000 recent messages.
    The LIMIT bounds the scan to 10k rows ordered by (channel_id, created_at),
    which may under-represent users active in higher-numbered channels.
    """
    stmt = (
        select(Message.author_id, Message.channel_id, Message.created_at)
        .join(Member, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False))
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.channel_id, Message.created_at.asc()).limit(10000)
    rows = (await session.execute(stmt)).all()

    gap = timedelta(minutes=5)
    response_times: dict[int, list[float]] = {}
    prev = None
    for row in rows:
        if (
            prev
            and prev.channel_id == row.channel_id
            and prev.author_id != row.author_id
            and (row.created_at - prev.created_at) <= gap
        ):
            delta = (row.created_at - prev.created_at).total_seconds()
            response_times.setdefault(row.author_id, []).append(delta)
        prev = row

    if not response_times:
        return []

    # Compute averages, require minimum 3 responses to qualify
    averages = [
        (author_id, sum(times) / len(times), len(times))
        for author_id, times in response_times.items()
        if len(times) >= 3
    ]
    averages.sort(key=lambda x: x[1])
    top = averages[:limit]

    if not top:
        return []

    all_ids = [a[0] for a in top]
    member_stmt = select(Member.id, Member.display_name, Member.username).where(
        Member.id.in_(all_ids)
    )
    member_rows = (await session.execute(member_stmt)).all()
    name_map = {r.id: r.display_name or r.username for r in member_rows}

    return [
        {
            "display_name": name_map.get(author_id, "Unknown"),
            "avg_seconds": round(avg, 1),
            "response_count": count,
        }
        for author_id, avg, count in top
    ]


async def get_awards(
    session: AsyncSession, after: datetime | None = None
) -> list[dict]:
    """Return fun award superlatives for top members in various categories."""

    async def _top_member(stmt_base):
        """Execute a grouped-by-author query and return the top result."""
        row = (await session.execute(stmt_base)).first()
        if not row:
            return None
        member_stmt = select(
            Member.display_name, Member.username, Member.avatar_url
        ).where(Member.id == row.author_id)
        member = (await session.execute(member_stmt)).first()
        if not member:
            return None
        return {
            "display_name": member.display_name or member.username,
            "avatar_url": member.avatar_url,
            "value": row.value,
        }

    awards = []

    # Night Owl: most messages 00:00-04:59 (Pacific Time)
    pacific_time = func.timezone("US/Pacific", Message.created_at)
    night_stmt = (
        select(Message.author_id, func.count().label("value"))
        .join(Member, Message.author_id == Member.id)
        .where(
            Member.is_bot.is_(False),
            func.extract("hour", pacific_time).between(0, 4),
        )
        .group_by(Message.author_id)
        .order_by(literal_column("value").desc())
        .limit(1)
    )
    if after:
        night_stmt = night_stmt.where(Message.created_at >= after)
    result = await _top_member(night_stmt)
    if result:
        awards.append(
            {
                "title": "Night Owl",
                "icon": "\U0001f989",
                "member_display_name": result["display_name"],
                "member_avatar_url": result["avatar_url"],
                "detail_text": f"{result['value']} messages between 12-4 AM",
            }
        )

    # Early Bird: most messages 05:00-09:59 (Pacific Time)
    early_stmt = (
        select(Message.author_id, func.count().label("value"))
        .join(Member, Message.author_id == Member.id)
        .where(
            Member.is_bot.is_(False),
            func.extract("hour", pacific_time).between(5, 9),
        )
        .group_by(Message.author_id)
        .order_by(literal_column("value").desc())
        .limit(1)
    )
    if after:
        early_stmt = early_stmt.where(Message.created_at >= after)
    result = await _top_member(early_stmt)
    if result:
        awards.append(
            {
                "title": "Early Bird",
                "icon": "\U0001f426",
                "member_display_name": result["display_name"],
                "member_avatar_url": result["avatar_url"],
                "detail_text": f"{result['value']} messages between 5-9 AM",
            }
        )

    # Emoji Monarch: highest emoji_count sum
    emoji_stmt = (
        select(Message.author_id, func.sum(Message.emoji_count).label("value"))
        .join(Member, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False))
        .group_by(Message.author_id)
        .order_by(literal_column("value").desc())
        .limit(1)
    )
    if after:
        emoji_stmt = emoji_stmt.where(Message.created_at >= after)
    result = await _top_member(emoji_stmt)
    if result:
        awards.append(
            {
                "title": "Emoji Monarch",
                "icon": "\U0001f451",
                "member_display_name": result["display_name"],
                "member_avatar_url": result["avatar_url"],
                "detail_text": f"{result['value']} emoji used",
            }
        )

    # Novelist: highest avg content length (min 50 messages)
    novelist_stmt = (
        select(
            Message.author_id,
            func.round(func.avg(Message.content_length)).label("value"),
        )
        .join(Member, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False))
        .group_by(Message.author_id)
        .having(func.count() >= 50)
        .order_by(literal_column("value").desc())
        .limit(1)
    )
    if after:
        novelist_stmt = novelist_stmt.where(Message.created_at >= after)
    result = await _top_member(novelist_stmt)
    if result:
        awards.append(
            {
                "title": "Novelist",
                "icon": "\U0001f4d6",
                "member_display_name": result["display_name"],
                "member_avatar_url": result["avatar_url"],
                "detail_text": f"Avg {int(result['value'])} chars per message",
            }
        )

    # Chatterbox: most messages overall
    chatter_stmt = (
        select(Message.author_id, func.count().label("value"))
        .join(Member, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False))
        .group_by(Message.author_id)
        .order_by(literal_column("value").desc())
        .limit(1)
    )
    if after:
        chatter_stmt = chatter_stmt.where(Message.created_at >= after)
    result = await _top_member(chatter_stmt)
    if result:
        awards.append(
            {
                "title": "Chatterbox",
                "icon": "\U0001f4ac",
                "member_display_name": result["display_name"],
                "member_avatar_url": result["avatar_url"],
                "detail_text": f"{result['value']} messages sent",
            }
        )

    # Editor: most edited messages
    editor_stmt = (
        select(Message.author_id, func.count().label("value"))
        .join(Member, Message.author_id == Member.id)
        .where(
            Member.is_bot.is_(False),
            Message.edited_at.isnot(None),
        )
        .group_by(Message.author_id)
        .order_by(literal_column("value").desc())
        .limit(1)
    )
    if after:
        editor_stmt = editor_stmt.where(Message.created_at >= after)
    result = await _top_member(editor_stmt)
    if result:
        awards.append(
            {
                "title": "Editor",
                "icon": "\u270f\ufe0f",
                "member_display_name": result["display_name"],
                "member_avatar_url": result["avatar_url"],
                "detail_text": f"{result['value']} messages edited",
            }
        )

    # Attachment Pro: most messages with attachments
    attach_stmt = (
        select(Message.author_id, func.count().label("value"))
        .join(Member, Message.author_id == Member.id)
        .where(
            Member.is_bot.is_(False),
            Message.has_attachments.is_(True),
        )
        .group_by(Message.author_id)
        .order_by(literal_column("value").desc())
        .limit(1)
    )
    if after:
        attach_stmt = attach_stmt.where(Message.created_at >= after)
    result = await _top_member(attach_stmt)
    if result:
        awards.append(
            {
                "title": "Attachment Pro",
                "icon": "\U0001f4ce",
                "member_display_name": result["display_name"],
                "member_avatar_url": result["avatar_url"],
                "detail_text": f"{result['value']} attachments shared",
            }
        )

    return awards


async def get_vocabulary_diversity(
    session: AsyncSession, limit: int = 10, after: datetime | None = None
) -> list[dict]:
    """Return vocabulary diversity (type-token ratio) for the most active users.

    TTR = unique_words / total_words. Higher ratio means more diverse vocabulary.
    """
    # Find top users by message count
    user_stmt = (
        select(Message.author_id, func.count().label("msg_count"))
        .join(Member, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False))
    )
    if after:
        user_stmt = user_stmt.where(Message.created_at >= after)
    user_stmt = (
        user_stmt.group_by(Message.author_id)
        .order_by(literal_column("msg_count").desc())
        .limit(limit)
    )
    top_users = (await session.execute(user_stmt)).all()
    if not top_users:
        return []

    top_ids = [r.author_id for r in top_users]

    # Batch-fetch recent messages for all top users
    msg_stmt = select(Message.author_id, Message.content).where(
        Message.author_id.in_(top_ids),
        Message.content.isnot(None),
    )
    if after:
        msg_stmt = msg_stmt.where(Message.created_at >= after)
    msg_stmt = msg_stmt.order_by(Message.created_at.desc()).limit(limit * 2000)
    rows = (await session.execute(msg_stmt)).all()

    # Group words by author and compute TTR
    author_words: dict[int, list[str]] = {uid: [] for uid in top_ids}
    for row in rows:
        cleaned = _clean_content(row.content.lower())
        words = WORD_PATTERN.findall(cleaned)
        filtered = [w for w in words if not _is_filtered_word(w)]
        author_words[row.author_id].extend(filtered)

    # Fetch member info
    member_stmt = select(Member.id, Member.display_name, Member.username).where(
        Member.id.in_(top_ids)
    )
    member_rows = (await session.execute(member_stmt)).all()
    member_map = {r.id: r.display_name or r.username for r in member_rows}

    results = []
    for uid in top_ids:
        words = author_words[uid]
        if len(words) < 10:
            continue
        unique = len(set(words))
        total = len(words)
        ttr = round(unique / total, 3)
        results.append(
            {
                "display_name": member_map.get(uid, "Unknown"),
                "ttr": ttr,
                "unique_words": unique,
                "total_words": total,
            }
        )

    results.sort(key=lambda x: x["ttr"], reverse=True)
    return results


async def get_conversation_flow(
    session: AsyncSession, after: datetime | None = None, gap_minutes: int = 5
) -> list[dict]:
    """Return top reply pairs based on consecutive messages in the same channel.

    Two messages count as a reply pair when they are in the same channel,
    from different authors, and within `gap_minutes` of each other.
    """
    stmt = (
        select(Message.author_id, Message.channel_id, Message.created_at)
        .join(Member, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False))
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.channel_id, Message.created_at.asc()).limit(10000)
    rows = (await session.execute(stmt)).all()

    gap = timedelta(minutes=gap_minutes)
    pair_counter: Counter[tuple[int, int]] = Counter()
    prev = None
    for row in rows:
        if (
            prev
            and prev.channel_id == row.channel_id
            and prev.author_id != row.author_id
            and (row.created_at - prev.created_at) <= gap
        ):
            pair_counter[(prev.author_id, row.author_id)] += 1
        prev = row

    if not pair_counter:
        return []

    # Get display names for all involved members
    top_pairs = pair_counter.most_common(20)
    all_ids = set()
    for (a, b), _ in top_pairs:
        all_ids.add(a)
        all_ids.add(b)

    member_stmt = select(Member.id, Member.display_name, Member.username).where(
        Member.id.in_(all_ids)
    )
    member_rows = (await session.execute(member_stmt)).all()
    name_map = {r.id: r.display_name or r.username for r in member_rows}

    return [
        {
            "from_user": name_map.get(a, "Unknown"),
            "to_user": name_map.get(b, "Unknown"),
            "count": count,
        }
        for (a, b), count in top_pairs
    ]


async def get_channel_activity(
    session: AsyncSession, after: datetime | None = None
) -> list[dict]:
    """Return all indexed channels with message count and last message date."""
    stmt = select(
        Channel.name,
        func.count(Message.id).label("count"),
        func.max(Message.created_at).label("last_message"),
    ).outerjoin(Message, Message.channel_id == Channel.id)
    if after:
        stmt = stmt.where(
            (Message.created_at >= after) | (Message.created_at.is_(None))
        )
    stmt = stmt.group_by(Channel.id).order_by(func.count(Message.id).desc())
    rows = (await session.execute(stmt)).all()
    return [
        {
            "name": r.name,
            "count": r.count,
            "last_message": r.last_message.strftime("%Y-%m-%d %H:%M")
            if r.last_message
            else None,
        }
        for r in rows
    ]


async def get_digest(session: AsyncSession) -> dict:
    """Return today-vs-yesterday and this-week-vs-last-week deltas.

    Always relative to the current UTC time — no ``after`` parameter.
    """
    now = datetime.now(UTC)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday_start = today_start - timedelta(days=1)

    # Monday of the current week
    week_start = today_start - timedelta(days=today_start.weekday())
    last_week_start = week_start - timedelta(weeks=1)

    async def _count(start: datetime, end: datetime) -> tuple[int, int]:
        """Return (message_count, unique_user_count) for a time range."""
        msg_q = (
            select(func.count())
            .select_from(Message)
            .where(Message.created_at >= start, Message.created_at < end)
        )
        user_q = (
            select(func.count(func.distinct(Message.author_id)))
            .select_from(Message)
            .where(Message.created_at >= start, Message.created_at < end)
        )
        msgs = await session.scalar(msg_q) or 0
        users = await session.scalar(user_q) or 0
        return msgs, users

    today_msgs, today_users = await _count(today_start, now)
    yesterday_msgs, yesterday_users = await _count(yesterday_start, today_start)
    week_msgs, week_users = await _count(week_start, now)
    last_week_msgs, last_week_users = await _count(last_week_start, week_start)

    def _pct(new: int, old: int) -> float:
        if old == 0:
            return 100.0 if new > 0 else 0.0
        return round((new - old) / old * 100, 1)

    return {
        "today_msgs": today_msgs,
        "yesterday_msgs": yesterday_msgs,
        "msg_delta_pct": _pct(today_msgs, yesterday_msgs),
        "today_users": today_users,
        "yesterday_users": yesterday_users,
        "user_delta_pct": _pct(today_users, yesterday_users),
        "week_msgs": week_msgs,
        "last_week_msgs": last_week_msgs,
        "week_msg_delta_pct": _pct(week_msgs, last_week_msgs),
        "week_users": week_users,
        "last_week_users": last_week_users,
        "week_user_delta_pct": _pct(week_users, last_week_users),
    }


async def get_unique_users_over_time(
    session: AsyncSession, days: int = 30, after: datetime | None = None
) -> list[dict]:
    """Return daily count of unique active users over time."""
    now = datetime.now(UTC)
    cutoff = after if after else now - timedelta(days=days)
    range_days = (now - cutoff).days
    day_col = func.date_trunc("day", Message.created_at).label("day")
    stmt = (
        select(
            day_col, func.count(func.distinct(Message.author_id)).label("unique_users")
        )
        .where(Message.created_at >= cutoff)
        .group_by(day_col)
        .order_by(day_col)
    )
    rows = (await session.execute(stmt)).all()

    counts_by_day = {r.day.strftime("%Y-%m-%d"): r.unique_users for r in rows}
    return [
        {
            "day": (cutoff + timedelta(days=i)).strftime("%Y-%m-%d"),
            "unique_users": counts_by_day.get(
                (cutoff + timedelta(days=i)).strftime("%Y-%m-%d"), 0
            ),
        }
        for i in range(range_days + 1)
    ]


async def get_word_cloud_data(
    session: AsyncSession, limit: int = 80, after: datetime | None = None
) -> list[dict]:
    """Return top words with counts for word cloud rendering (larger set)."""
    stmt = select(Message.content).where(Message.content.isnot(None))
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(5000)
    rows = (await session.execute(stmt)).scalars().all()

    counter: Counter[str] = Counter()
    for content in rows:
        cleaned = _clean_content(content.lower())
        words = WORD_PATTERN.findall(cleaned)
        counter.update(w for w in words if not _is_filtered_word(w))

    return [
        {"word": word, "count": count} for word, count in counter.most_common(limit)
    ]


async def get_sentiment_trend(
    session: AsyncSession, days: int = 30, after: datetime | None = None
) -> list[dict]:
    """Return daily sentiment counts based on simple keyword matching.

    Each day gets a ``positive`` and ``negative`` count representing the total
    number of positive/negative keyword hits found in that day's messages.
    """
    now = datetime.now(UTC)
    cutoff = after if after else now - timedelta(days=days)
    range_days = (now - cutoff).days

    stmt = (
        select(Message.created_at, Message.content)
        .where(Message.content.isnot(None), Message.created_at >= cutoff)
        .order_by(Message.created_at.desc())
        .limit(5000)
    )
    rows = (await session.execute(stmt)).all()

    pos_by_day: dict[str, int] = {}
    neg_by_day: dict[str, int] = {}
    for row in rows:
        day_str = row.created_at.strftime("%Y-%m-%d")
        cleaned = _clean_content(row.content.lower())
        words = WORD_PATTERN.findall(cleaned)
        pos = sum(1 for w in words if w in POSITIVE_WORDS)
        neg = sum(1 for w in words if w in NEGATIVE_WORDS)
        pos_by_day[day_str] = pos_by_day.get(day_str, 0) + pos
        neg_by_day[day_str] = neg_by_day.get(day_str, 0) + neg

    return [
        {
            "day": (cutoff + timedelta(days=i)).strftime("%Y-%m-%d"),
            "positive": pos_by_day.get(
                (cutoff + timedelta(days=i)).strftime("%Y-%m-%d"), 0
            ),
            "negative": neg_by_day.get(
                (cutoff + timedelta(days=i)).strftime("%Y-%m-%d"), 0
            ),
        }
        for i in range(range_days + 1)
    ]


# ---------------------------------------------------------------------------
# Catchphrase / meme lifespans
# ---------------------------------------------------------------------------


def _accumulate_phrase_stats(
    rows: list,
) -> tuple[
    Counter,
    dict[str, set[int]],
    dict[str, Counter],
    dict[str, datetime],
    dict[str, datetime],
]:
    """Extract n-gram stats from message rows.

    Returns (phrase_counts, phrase_users, phrase_weekly, phrase_first,
    phrase_last) accumulators ready for ``_build_catchphrase_result``.
    """
    phrase_counts: Counter = Counter()
    phrase_users: dict[str, set[int]] = {}
    phrase_weekly: dict[str, Counter] = {}
    phrase_first: dict[str, datetime] = {}
    phrase_last: dict[str, datetime] = {}

    for row in rows:
        ngrams = _extract_ngrams(row.content)
        week_monday = row.created_at.date() - timedelta(days=row.created_at.weekday())
        week_key = week_monday.isoformat()

        for ng in ngrams:
            phrase_counts[ng] += 1
            phrase_users.setdefault(ng, set()).add(row.author_id)
            phrase_weekly.setdefault(ng, Counter())[week_key] += 1

            if ng not in phrase_first or row.created_at < phrase_first[ng]:
                phrase_first[ng] = row.created_at
            if ng not in phrase_last or row.created_at > phrase_last[ng]:
                phrase_last[ng] = row.created_at

    return phrase_counts, phrase_users, phrase_weekly, phrase_first, phrase_last


def _prune_phrase_stats(
    phrase_counts: Counter,
    phrase_users: dict[str, set[int]],
    phrase_weekly: dict[str, Counter],
    phrase_first: dict[str, datetime],
    phrase_last: dict[str, datetime],
    *,
    min_uses: int,
    min_users: int,
) -> None:
    """Discard phrases that can never qualify, freeing memory."""
    to_remove = [
        p
        for p in phrase_counts
        if phrase_counts[p] < min_uses or len(phrase_users.get(p, set())) < min_users
    ]
    for p in to_remove:
        del phrase_counts[p]
        phrase_users.pop(p, None)
        phrase_weekly.pop(p, None)
        phrase_first.pop(p, None)
        phrase_last.pop(p, None)


def _build_catchphrase_result(
    phrase_counts: Counter,
    phrase_users: dict[str, set[int]],
    phrase_weekly: dict[str, Counter],
    phrase_first: dict[str, datetime],
    phrase_last: dict[str, datetime],
    *,
    min_uses: int,
    min_users: int,
    limit: int = 20,
    include_unique_users: bool = True,
) -> dict:
    """Shared logic for building the catchphrase lifespan response."""
    now = datetime.now(UTC)
    current_week = now.date() - timedelta(days=now.weekday())
    prev_week = current_week - timedelta(weeks=1)

    qualifying = [
        p
        for p, count in phrase_counts.items()
        if count >= min_uses and len(phrase_users.get(p, set())) >= min_users
    ]
    qualifying.sort(key=lambda p: phrase_counts[p], reverse=True)
    qualifying = qualifying[:limit]

    phrases: list[dict] = []
    timelines: dict[str, list[dict]] = {}

    for phrase in qualifying:
        weekly = phrase_weekly[phrase]
        sorted_weeks = sorted(weekly.keys())
        peak_week = max(sorted_weeks, key=lambda w: weekly[w])
        peak_count = weekly[peak_week]

        cur_key = current_week.isoformat()
        prev_key = prev_week.isoformat()
        cur_count = weekly.get(cur_key, 0)
        prev_count = weekly.get(prev_key, 0)

        if cur_count == 0:
            status = "dead"
        elif cur_count >= prev_count:
            # Includes flat week-over-week; "rising" means not declining
            status = "rising"
        else:
            status = "peaked"

        entry: dict = {
            "phrase": phrase,
            "total_uses": phrase_counts[phrase],
            "first_seen": phrase_first[phrase].strftime("%Y-%m-%d"),
            "last_seen": phrase_last[phrase].strftime("%Y-%m-%d"),
            "peak_week": peak_week,
            "peak_count": peak_count,
            "status": status,
        }
        if include_unique_users:
            entry["unique_users"] = len(phrase_users[phrase])
        phrases.append(entry)

        timelines[phrase] = [{"week": w, "count": weekly[w]} for w in sorted_weeks]

    return {"phrases": phrases, "timelines": timelines}


async def get_catchphrase_lifespans(
    session: AsyncSession, after: datetime | None = None
) -> dict:
    """Detect multi-word catchphrases and track their rise, peak, and decline.

    Extracts 2-4 word n-grams from recent messages and groups usage by ISO
    week. Phrases need at least 5 total uses from 2+ different users to
    qualify as a catchphrase. Returns summary cards and per-phrase weekly
    timelines.

    N-gram extraction over 15,000 messages is heavier than single-word
    counting. Consider caching or materialized views at high volume.
    """
    stmt = select(Message.content, Message.created_at, Message.author_id).where(
        Message.content.isnot(None)
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(15_000)
    rows = (await session.execute(stmt)).all()

    stats = _accumulate_phrase_stats(rows)
    _prune_phrase_stats(*stats, min_uses=5, min_users=2)

    return _build_catchphrase_result(*stats, min_uses=5, min_users=2)


async def get_user_catchphrase_lifespans(
    session: AsyncSession, member_id: int, after: datetime | None = None
) -> dict:
    """Per-user version of catchphrase lifespan detection.

    Same algorithm as the server-wide version but filtered to a single
    user's messages. Lower threshold (3 uses) since individual output
    is smaller. Scans up to 5,000 messages.
    """
    stmt = select(Message.content, Message.created_at, Message.author_id).where(
        Message.content.isnot(None), Message.author_id == member_id
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(5_000)
    rows = (await session.execute(stmt)).all()

    stats = _accumulate_phrase_stats(rows)
    _prune_phrase_stats(*stats, min_uses=3, min_users=1)

    return _build_catchphrase_result(
        *stats, min_uses=3, min_users=1, include_unique_users=False
    )


# ---------------------------------------------------------------------------
# Brainrot / meme analytics
# ---------------------------------------------------------------------------

_WHITESPACE_RE = re.compile(r"\s+")

# Cached brainrot matching structures (populated on first use).
_brainrot_cache: tuple[re.Pattern | None, list[str]] | None = None


def _normalize_for_brainrot(text: str) -> str:
    """Lowercase, strip URLs, collapse whitespace — shared by all brainrot queries."""
    return _WHITESPACE_RE.sub(" ", _clean_content(text.lower()).strip())


def _build_brainrot_pattern(
    single_words: frozenset[str],
) -> re.Pattern | None:
    """Build a compiled regex for single brainrot words with word boundaries.

    Returns None if the set is empty. Words are sorted longest-first
    so that longer matches take priority in alternation.
    """
    if not single_words:
        return None
    escaped = sorted(single_words, key=len, reverse=True)
    pattern = r"\b(?:" + "|".join(re.escape(w) for w in escaped) + r")\b"
    return re.compile(pattern, re.IGNORECASE)


def _count_brainrot_in_message(
    normalized: str,
    single_pattern: re.Pattern | None,
    multi_phrases: list[str],
) -> tuple[int, Counter[str]]:
    """Count brainrot hits in a single normalized message.

    Multi-word phrases are matched first.  Any single-word match that
    falls inside an already-matched multi-word span is skipped so that
    e.g. ``"no cap"`` does not also count ``"cap"`` separately.

    Returns ``(total_count, per_term_counter)``.
    """
    term_counts: Counter[str] = Counter()

    # Track character spans consumed by multi-word matches to prevent
    # double-counting when a single word is part of a matched phrase.
    matched_spans: list[tuple[int, int]] = []

    for phrase in multi_phrases:
        start = 0
        while True:
            idx = normalized.find(phrase, start)
            if idx == -1:
                break
            before_ok = idx == 0 or not normalized[idx - 1].isalnum()
            end_idx = idx + len(phrase)
            after_ok = end_idx >= len(normalized) or not normalized[end_idx].isalnum()
            if before_ok and after_ok:
                term_counts[phrase] += 1
                matched_spans.append((idx, end_idx))
            start = idx + 1

    if single_pattern:
        for match in single_pattern.finditer(normalized):
            m_start = match.start()
            # Skip if this match overlaps any multi-word span
            if any(s <= m_start < e for s, e in matched_spans):
                continue
            term_counts[match.group().lower()] += 1

    total = sum(term_counts.values())
    return total, term_counts


def _prepare_brainrot_matching() -> tuple[re.Pattern | None, list[str]] | None:
    """Load brainrot words and return cached matching structures.

    Returns ``(single_pattern, multi_phrases)`` or *None* if no
    brainrot words are configured.  The result is cached for the
    lifetime of the process (the word list is loaded once).
    """
    global _brainrot_cache  # noqa: PLW0603
    if _brainrot_cache is not None:
        return _brainrot_cache

    brainrot_words = settings.load_brainrot_words()
    if not brainrot_words:
        return None

    multi_phrases = sorted(
        [w for w in brainrot_words if " " in w], key=len, reverse=True
    )
    # Exclude single words that are fully contained as a suffix/prefix
    # of a multi-word phrase to further reduce overlap risk.
    multi_word_parts: set[str] = set()
    for phrase in multi_phrases:
        multi_word_parts.update(phrase.split())
    single_words = frozenset(
        w for w in brainrot_words if " " not in w and w not in multi_word_parts
    )
    single_pattern = _build_brainrot_pattern(single_words)

    _brainrot_cache = (single_pattern, multi_phrases)
    return _brainrot_cache


async def get_brainrot_leaderboard(
    session: AsyncSession, limit: int = 10, after: datetime | None = None
) -> list[dict]:
    """Return the top users by brainrot keyword usage + copypasta count."""

    matching = _prepare_brainrot_matching()
    if matching is None:
        return []
    single_pattern, multi_phrases = matching

    stmt = (
        select(Message.author_id, Message.content)
        .join(Member, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False), Message.content.isnot(None))
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(10_000)
    rows = (await session.execute(stmt)).all()

    keyword_counter: Counter[int] = Counter()
    copypasta_counter: Counter[int] = Counter()

    # Track normalized content -> author_ids for copypasta detection.
    # Only messages >= 20 chars are tracked to avoid flagging short
    # common phrases like "lol" or "gg".
    content_authors: dict[str, list[int]] = {}

    for row in rows:
        normalized = _normalize_for_brainrot(row.content)

        total, _terms = _count_brainrot_in_message(
            normalized, single_pattern, multi_phrases
        )
        if total:
            keyword_counter[row.author_id] += total

        if len(normalized) >= 20:
            content_authors.setdefault(normalized, []).append(row.author_id)

    # Copypasta: content appearing 3+ times from 2+ unique users
    for _content, authors in content_authors.items():
        if len(authors) >= 3 and len(set(authors)) >= 2:
            for aid in authors:
                copypasta_counter[aid] += 1

    all_users = set(keyword_counter) | set(copypasta_counter)
    if not all_users:
        return []

    scored = [
        (
            uid,
            keyword_counter.get(uid, 0),
            copypasta_counter.get(uid, 0),
            keyword_counter.get(uid, 0) + copypasta_counter.get(uid, 0),
        )
        for uid in all_users
    ]
    scored.sort(key=lambda x: x[3], reverse=True)
    scored = scored[:limit]

    top_ids = [uid for uid, *_ in scored]
    member_stmt = select(
        Member.id, Member.display_name, Member.username, Member.avatar_url
    ).where(Member.id.in_(top_ids))
    member_rows = (await session.execute(member_stmt)).all()
    member_map = {
        r.id: {"display_name": r.display_name or r.username, "avatar_url": r.avatar_url}
        for r in member_rows
    }

    return [
        {
            "display_name": member_map[uid]["display_name"],
            "avatar_url": member_map[uid]["avatar_url"],
            "keyword_count": kw,
            "copypasta_count": cp,
            "total_score": total,
        }
        for uid, kw, cp, total in scored
        if uid in member_map
    ]


async def get_top_brainrot_terms(
    session: AsyncSession, limit: int = 15, after: datetime | None = None
) -> list[dict]:
    """Return the most-used brainrot terms across all messages."""

    matching = _prepare_brainrot_matching()
    if matching is None:
        return []
    single_pattern, multi_phrases = matching

    stmt = select(Message.content).where(Message.content.isnot(None))
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(10_000)
    rows = (await session.execute(stmt)).scalars().all()

    counter: Counter[str] = Counter()
    for content in rows:
        _total, terms = _count_brainrot_in_message(
            _normalize_for_brainrot(content), single_pattern, multi_phrases
        )
        counter.update(terms)

    return [
        {"term": term, "count": count} for term, count in counter.most_common(limit)
    ]


async def get_brainrot_trend(
    session: AsyncSession, days: int = 30, after: datetime | None = None
) -> list[dict]:
    """Return daily brainrot keyword hit counts over time."""

    matching = _prepare_brainrot_matching()
    if matching is None:
        return []
    single_pattern, multi_phrases = matching

    now = datetime.now(UTC)
    cutoff = after if after else now - timedelta(days=days)
    range_days = (now - cutoff).days

    stmt = (
        select(Message.created_at, Message.content)
        .where(Message.content.isnot(None), Message.created_at >= cutoff)
        .order_by(Message.created_at.desc())
        .limit(5_000)
    )
    rows = (await session.execute(stmt)).all()

    counts_by_day: dict[str, int] = {}
    for row in rows:
        day_str = row.created_at.strftime("%Y-%m-%d")
        total, _terms = _count_brainrot_in_message(
            _normalize_for_brainrot(row.content), single_pattern, multi_phrases
        )
        if total:
            counts_by_day[day_str] = counts_by_day.get(day_str, 0) + total

    return [
        {
            "day": (cutoff + timedelta(days=i)).strftime("%Y-%m-%d"),
            "count": counts_by_day.get(
                (cutoff + timedelta(days=i)).strftime("%Y-%m-%d"), 0
            ),
        }
        for i in range(range_days + 1)
    ]


async def get_user_brainrot_stats(
    session: AsyncSession,
    member_id: int,
    limit: int = 10,
    after: datetime | None = None,
) -> dict:
    """Return per-user brainrot breakdown: top terms + repeated message count."""

    matching = _prepare_brainrot_matching()
    if matching is None:
        return {"top_terms": [], "repeated_msg_count": 0, "total_keyword_hits": 0}

    single_pattern, multi_phrases = matching

    stmt = select(Message.content).where(
        Message.author_id == member_id, Message.content.isnot(None)
    )
    if after:
        stmt = stmt.where(Message.created_at >= after)
    stmt = stmt.order_by(Message.created_at.desc()).limit(5_000)
    rows = (await session.execute(stmt)).scalars().all()

    term_counter: Counter[str] = Counter()
    total_hits = 0
    content_counts: Counter[str] = Counter()

    for content in rows:
        normalized = _normalize_for_brainrot(content)

        count, terms = _count_brainrot_in_message(
            normalized, single_pattern, multi_phrases
        )
        total_hits += count
        term_counter.update(terms)

        # Track repeated messages (same content sent more than once by this user)
        if len(normalized) >= 20:
            content_counts[normalized] += 1

    repeated_msg_count = sum(c for c in content_counts.values() if c >= 2)

    return {
        "top_terms": [
            {"term": t, "count": c} for t, c in term_counter.most_common(limit)
        ],
        "repeated_msg_count": repeated_msg_count,
        "total_keyword_hits": total_hits,
    }


def server_start_year(guild_id: int, fallback_dates: list[datetime | None]) -> int:
    """Return the first year of the Member Timeline (Server Creation Date's year).

    Uses the Discord snowflake of the Server when configured; otherwise the
    earliest known date; otherwise the current UTC year.
    """
    if guild_id:
        return discord.utils.snowflake_time(guild_id).year
    known = [d for d in fallback_dates if d is not None]
    if known:
        return min(known).astimezone(UTC).year
    return datetime.now(UTC).year


async def get_timeline_start_year(session: AsyncSession, guild_id: int) -> int:
    """Return the first Member Timeline year, querying dates only if needed."""
    if guild_id:
        return server_start_year(guild_id, [])
    min_join = await session.scalar(
        select(func.min(Member.joined_at)).where(Member.is_bot.is_(False))
    )
    min_msg = await session.scalar(select(func.min(Message.created_at)))
    return server_start_year(guild_id, [min_join, min_msg])


def empty_member_timeline() -> dict:
    """Return Member Timeline data with no Members (used when loading fails)."""
    return {
        "years": [datetime.now(UTC).year],
        "members": [],
        "statuses": [],
        "message_counts": {},
    }


async def _member_message_activity(
    session: AsyncSession,
) -> tuple[dict[int, datetime], dict[str, dict[str, int]]]:
    """Scan human Members' messages once for first-seen dates and yearly counts.

    Returns ``(first_seen, message_counts)``: first_seen maps member ID to the
    earliest message time; message_counts maps member ID (str) to
    ``{year (str): count}`` in UTC calendar years.
    """
    # Pin to UTC: EXTRACT on timestamptz otherwise uses the session time zone
    year_col = func.extract("year", func.timezone("UTC", Message.created_at))
    stmt = (
        select(
            Message.author_id,
            year_col.label("yr"),
            func.count(),
            func.min(Message.created_at),
        )
        .join(Member, Member.id == Message.author_id)
        .where(Member.is_bot.is_(False))
        .group_by(Message.author_id, year_col)
    )
    first_seen: dict[int, datetime] = {}
    message_counts: dict[str, dict[str, int]] = {}
    for author_id, yr, count, earliest in (await session.execute(stmt)).all():
        message_counts.setdefault(str(author_id), {})[str(int(yr))] = count
        if author_id not in first_seen or earliest < first_seen[author_id]:
            first_seen[author_id] = earliest
    return first_seen, message_counts


def build_sidebar_members(rows, first_seen: dict[int, datetime]) -> list[dict]:
    """Turn Member rows into Member sidebar entries, sorted by group year then date.

    Shared by the Member Timeline and Tier List pages.

    Members are grouped by Join Date year, or by first-seen year when the Join
    Date is unknown; Members with neither go last under "Unknown".
    """
    entries = []
    for r in rows:
        seen = first_seen.get(r.id)
        anchor = r.joined_at or seen
        entries.append(
            (
                anchor,
                {
                    "id": str(r.id),
                    "display_name": r.display_name or r.username,
                    "username": r.username,
                    "avatar_url": r.avatar_url,
                    "joined_at": r.joined_at.isoformat() if r.joined_at else None,
                    "first_seen": seen.isoformat() if seen else None,
                    "departed": r.departed_at is not None,
                    "lurker": r.departed_at is None and seen is None,
                    "group_year": anchor.astimezone(UTC).year if anchor else None,
                },
            )
        )
    entries.sort(
        key=lambda e: (
            e[0] is None,
            e[0].timestamp() if e[0] else 0,
            e[1]["display_name"].lower(),
        )
    )
    return [member for _, member in entries]


async def _all_year_statuses(session: AsyncSession) -> list[dict]:
    """Return every saved Year Status with the member ID as a string."""
    rows = (
        await session.execute(
            select(
                YearStatus.member_id,
                YearStatus.year,
                YearStatus.status,
                YearStatus.note,
            )
        )
    ).all()
    return [
        {
            "member_id": str(r.member_id),
            "year": r.year,
            "status": r.status,
            "note": r.note,
        }
        for r in rows
    ]


async def _human_member_rows(session: AsyncSession) -> list:
    """Return the columns the Member sidebar needs for every human Member."""
    return (
        await session.execute(
            select(
                Member.id,
                Member.username,
                Member.display_name,
                Member.avatar_url,
                Member.joined_at,
                Member.departed_at,
            ).where(Member.is_bot.is_(False))
        )
    ).all()


async def get_sidebar_members(session: AsyncSession) -> list[dict]:
    """Return every human Member as a sidebar entry (see build_sidebar_members)."""
    first_seen_stmt = (
        select(Message.author_id, func.min(Message.created_at))
        .join(Member, Member.id == Message.author_id)
        .where(Member.is_bot.is_(False))
        .group_by(Message.author_id)
    )
    first_seen = dict((await session.execute(first_seen_stmt)).all())
    return build_sidebar_members(await _human_member_rows(session), first_seen)


async def get_member_timeline(session: AsyncSession, guild_id: int) -> dict:
    """Return everything the Member Timeline page needs as plain data.

    Member IDs are strings because Discord snowflakes exceed JavaScript's
    Number.MAX_SAFE_INTEGER. Years are UTC calendar years.
    """
    member_rows = await _human_member_rows(session)
    first_seen, message_counts = await _member_message_activity(session)
    start_year = await get_timeline_start_year(session, guild_id)

    return {
        "years": list(range(start_year, datetime.now(UTC).year + 1)),
        "members": build_sidebar_members(member_rows, first_seen),
        "statuses": await _all_year_statuses(session),
        "message_counts": message_counts,
    }


async def get_tier_lists(session: AsyncSession) -> list[dict]:
    """Return every Tier List as ``{"id", "name"}``, oldest first."""
    rows = (
        await session.execute(
            select(TierList.id, TierList.name).order_by(
                TierList.created_at, TierList.id
            )
        )
    ).all()
    return [{"id": r.id, "name": r.name} for r in rows]


async def get_tier_list(session: AsyncSession, list_id: int) -> dict | None:
    """Return one Tier List with its placements, or None if it does not exist.

    ``tiers`` maps every Tier (S first) to Member IDs as strings, best-ranked
    first. Members on no Tier are Unranked.
    """
    tier_list = (
        await session.execute(
            select(TierList.id, TierList.name).where(TierList.id == list_id)
        )
    ).first()
    if tier_list is None:
        return None
    rows = (
        await session.execute(
            select(TierPlacement.tier, TierPlacement.member_id)
            .where(TierPlacement.tier_list_id == list_id)
            .order_by(TierPlacement.tier, TierPlacement.position)
        )
    ).all()
    tiers: dict[str, list[str]] = {tier: [] for tier in TIERS}
    for tier, member_id in rows:
        tiers[tier].append(str(member_id))
    return {"id": tier_list.id, "name": tier_list.name, "tiers": tiers}
