"""Full-year Wrapped analytics for both server-wide and personal recaps.

Computes calendar-year statistics in US/Pacific time (matching the dashboard's
hour-of-day and export conventions) using both core message history and the
enriched metadata (reactions, explicit replies, mentions, and threads).
"""

from collections import Counter
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from dashboard.queries import (
    EMOJI_PATTERN,
    URL_PATTERN,
    WORD_PATTERN,
    _accumulate_phrase_stats,
    _build_catchphrase_result,
    _clean_content,
    _count_brainrot_in_message,
    _is_filtered_word,
    _normalize_for_brainrot,
    _prepare_brainrot_matching,
    _prune_phrase_stats,
)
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

WRAPPED_TZ = ZoneInfo("US/Pacific")
DEFAULT_WRAPPED_YEAR = 2026
TEXT_SCAN_LIMIT = 100_000

MONTH_NAMES = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

# PostgreSQL EXTRACT(dow): 0=Sunday .. 6=Saturday
DOW_NAMES = (
    "Sunday",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
)

LAUGH_REACTION_EMOJIS = frozenset({"😂", "🤣", "💀", "☠️", "☠", "😭", "😹", "😆", "😝"})

_DOMAIN_ALIASES = {
    "youtu.be": "youtube.com",
    "music.youtube.com": "youtube.com",
    "twitter.com": "x.com",
    "fxtwitter.com": "x.com",
    "vxtwitter.com": "x.com",
    "fixupx.com": "x.com",
    "vm.tiktok.com": "tiktok.com",
    "vt.tiktok.com": "tiktok.com",
    "old.reddit.com": "reddit.com",
    "open.spotify.com": "spotify.com",
    "ddinstagram.com": "instagram.com",
    "instagr.am": "instagram.com",
}

_IGNORED_DOMAINS = frozenset(
    {"cdn.discordapp.com", "media.discordapp.net", "discord.com", "discordapp.com"}
)


def wrapped_year_bounds(year: int) -> tuple[datetime, datetime]:
    """Return ``(start_utc, end_utc)`` for calendar ``year`` in US/Pacific time."""
    start = datetime(year, 1, 1, tzinfo=WRAPPED_TZ).astimezone(UTC)
    end = datetime(year + 1, 1, 1, tzinfo=WRAPPED_TZ).astimezone(UTC)
    return start, end


def format_hour_label(hour: int) -> str:
    """Format a 0-23 hour as a human label like ``'12 AM'`` or ``'11 PM'``."""
    h = hour % 24
    if h == 0:
        return "12 AM"
    if h < 12:
        return f"{h} AM"
    if h == 12:
        return "12 PM"
    return f"{h - 12} PM"


def pct_delta(new: int, old: int) -> float | None:
    """Percentage change from ``old`` to ``new``, or None when ``old == 0``."""
    if old <= 0:
        return None
    return round((new - old) / old * 100, 1)


def truncate_snippet(text: str | None, max_len: int = 180) -> str:
    """Collapse whitespace and truncate a message excerpt cleanly."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def extract_domains(text: str) -> list[str]:
    """Extract normalized shareable domains from URLs inside ``text``."""
    domains: list[str] = []
    for raw_url in URL_PATTERN.findall(text):
        url = raw_url if "://" in raw_url else f"https://{raw_url}"
        try:
            host = (urlsplit(url).hostname or "").lower().strip(".")
        except ValueError:
            continue
        if not host or "." not in host:
            continue
        for prefix in ("www.", "m.", "mobile."):
            if host.startswith(prefix):
                host = host[len(prefix) :]
        host = _DOMAIN_ALIASES.get(host, host)
        if host in _IGNORED_DOMAINS:
            continue
        domains.append(host)
    return domains


def compute_longest_streak(
    dates: Iterable[date],
) -> tuple[int, str | None, str | None]:
    """Return ``(length_days, start_iso, end_iso)`` for the longest daily streak."""
    unique = sorted(set(dates))
    if not unique:
        return 0, None, None

    best_len = 1
    best_start = unique[0]
    best_end = unique[0]

    cur_len = 1
    cur_start = unique[0]

    for idx in range(1, len(unique)):
        if unique[idx] == unique[idx - 1] + timedelta(days=1):
            cur_len += 1
        else:
            if cur_len > best_len:
                best_len = cur_len
                best_start = cur_start
                best_end = unique[idx - 1]
            cur_len = 1
            cur_start = unique[idx]

    if cur_len > best_len:
        best_len = cur_len
        best_start = cur_start
        best_end = unique[-1]

    return best_len, best_start.isoformat(), best_end.isoformat()


def _is_laugh_emoji(emoji: str) -> bool:
    if emoji in LAUGH_REACTION_EMOJIS:
        return True
    lower = emoji.lower()
    return any(
        token in lower for token in ("kek", "lul", "lmao", "rofl", "skull", "laugh")
    )


def compute_server_persona(stats: dict) -> dict:
    """Assign a fun server-wide 2026 personality title from key metrics."""
    total = stats.get("total_messages", 0)
    if total == 0:
        return {
            "title": "The Silent Archive",
            "subtitle": "No messages recorded in this year yet.",
            "emoji": "🌌",
            "accent": "#8b5cf6",
        }

    peak_hour = (stats.get("peak_hour") or {}).get("hour", 12)
    night_pct = stats.get("night_owl_pct", 0.0)
    reactions = stats.get("total_reactions", 0)
    brainrot = stats.get("brainrot_total_hits", 0)
    attachments = stats.get("total_attachments", 0)

    if night_pct >= 22 or peak_hour in (0, 1, 2, 3, 23):
        return {
            "title": "Certified Late-Night Yappers",
            "subtitle": (
                "Sleep is optional when the group chat hits its stride after dark."
            ),
            "emoji": "🌙",
            "accent": "#a855f7",
        }
    if reactions >= max(50, total * 0.25):
        return {
            "title": "The Reaction Factory",
            "subtitle": "Every banger got a standing ovation in emoji form.",
            "emoji": "🔥",
            "accent": "#f59e0b",
        }
    if brainrot >= max(50, total * 0.08):
        return {
            "title": "Terminally Online Brainrot HQ",
            "subtitle": "Pure unfiltered internet culture, 365 days straight.",
            "emoji": "🧠",
            "accent": "#ec4899",
        }
    if attachments >= max(50, total * 0.2):
        return {
            "title": "The Media & Meme Vault",
            "subtitle": (
                "Why say it with words when a screenshot or clip says it better?"
            ),
            "emoji": "📸",
            "accent": "#06b6d4",
        }
    return {
        "title": "The Unstoppable Group Chat",
        "subtitle": "Consistent chaos, inside jokes, and nonstop momentum all year.",
        "emoji": "⚡",
        "accent": "#e94560",
    }


def compute_member_persona(stats: dict) -> dict:
    """Compute a personalized 2026 Discord archetype and earned badges."""
    total = stats.get("total_messages", 0)
    if total == 0:
        return {
            "title": "The Phantom Lurker",
            "subtitle": "Saw everything. Said nothing. Respected the silence.",
            "emoji": "👻",
            "accent": "#64748b",
            "badges": ["Professional Lurker"],
        }

    rank = stats.get("rank") or 999
    percentile = stats.get("percentile") or 100
    night_pct = stats.get("night_owl_pct", 0.0)
    avg_len = stats.get("avg_message_length", 0.0)
    reactions_received = stats.get("total_reactions_received", 0)
    brainrot_hits = stats.get("brainrot_hits", 0)
    attachments = stats.get("attachments_shared", 0)
    edited = stats.get("messages_edited", 0)
    streak = stats.get("longest_streak_days", 0)
    links = stats.get("links_shared", 0)

    badges: list[str] = []
    if rank == 1:
        badges.append("👑 #1 Chatter")
    elif rank <= 3:
        badges.append(f"🏆 Top 3 (#{rank})")
    elif percentile <= 10:
        badges.append(f"⭐ Top {max(1, int(percentile))}%")
    if streak >= 30:
        badges.append(f"🔥 {streak}-Day Streak")
    elif streak >= 7:
        badges.append(f"⚡ {streak}-Day Streak")
    if night_pct >= 25:
        badges.append("🦉 Night Owl")
    if reactions_received >= 50:
        badges.append(f"💥 {reactions_received} Reactions")
    if avg_len >= 90:
        badges.append("📖 Essayist")
    if attachments >= 25:
        badges.append("📎 Media Dropper")
    if brainrot_hits >= 25:
        badges.append("🧠 Brainrot Certified")
    if edited >= 20:
        badges.append("✏️ Perfectionist")

    if rank == 1:
        persona = (
            "The Main Character",
            "The server literally ran on your keyboard this year.",
            "👑",
            "#f59e0b",
        )
    elif night_pct >= 28:
        persona = (
            "The 3 AM Philosopher",
            "Your best takes arrive when everyone else is asleep.",
            "🦉",
            "#a855f7",
        )
    elif reactions_received >= max(20, total * 0.5):
        persona = (
            "The Crowd Favorite",
            "Quality over quantity — when you post, the server reacts.",
            "🌟",
            "#eab308",
        )
    elif avg_len >= 100 and total >= 15:
        persona = (
            "The Novelist",
            "Never used five words when a full paragraph would do.",
            "📖",
            "#10b981",
        )
    elif brainrot_hits >= max(15, total * 0.12):
        persona = (
            "Certified Brainrot Merchant",
            "Keeping the server's slang vocabulary dangerously up to date.",
            "🧠",
            "#ec4899",
        )
    elif links >= max(15, total * 0.25) or attachments >= max(20, total * 0.25):
        persona = (
            "The Link & Meme Curator",
            "Half your messages were drops the chat didn't know it needed.",
            "🎬",
            "#06b6d4",
        )
    elif total < 25:
        persona = (
            "The Silent Sniper",
            "Rare appearances, surgical precision.",
            "🎯",
            "#38bdf8",
        )
    else:
        persona = (
            "The Heartbeat of the Chat",
            "Always in the mix, keeping the conversation alive all year.",
            "⚡",
            "#e94560",
        )

    return {
        "title": persona[0],
        "subtitle": persona[1],
        "emoji": persona[2],
        "accent": persona[3],
        "badges": badges[:6],
    }


async def get_wrapped_years(session: AsyncSession) -> list[int]:
    """Return calendar years (descending) that have messages, always including 2026."""
    pacific_time = func.timezone("US/Pacific", Message.created_at)
    year_col = func.extract("year", pacific_time).label("yr")
    stmt = (
        select(year_col)
        .join(Member, Message.author_id == Member.id)
        .where(Member.is_bot.is_(False))
        .group_by(year_col)
    )
    rows = (await session.execute(stmt)).scalars().all()
    years = {int(y) for y in rows if y is not None}
    years.add(DEFAULT_WRAPPED_YEAR)
    return sorted(years, reverse=True)


async def _fetch_member_map(
    session: AsyncSession, member_ids: Iterable[int]
) -> dict[int, dict]:
    ids = list(set(member_ids))
    if not ids:
        return {}
    stmt = select(
        Member.id,
        Member.username,
        Member.display_name,
        Member.avatar_url,
        Member.departed_at,
    ).where(Member.id.in_(ids))
    rows = (await session.execute(stmt)).all()
    return {
        r.id: {
            "id": str(r.id),
            "username": r.username,
            "display_name": r.display_name or r.username,
            "avatar_url": r.avatar_url,
            "departed": r.departed_at is not None,
        }
        for r in rows
    }


async def _fetch_reaction_breakdowns(
    session: AsyncSession, message_ids: list[int]
) -> dict[int, list[dict]]:
    if not message_ids:
        return {}
    stmt = (
        select(
            MessageReaction.message_id,
            MessageReaction.emoji,
            MessageReaction.count,
        )
        .where(MessageReaction.message_id.in_(message_ids))
        .order_by(MessageReaction.count.desc())
    )
    rows = (await session.execute(stmt)).all()
    by_msg: dict[int, list[dict]] = {}
    for r in rows:
        by_msg.setdefault(r.message_id, []).append({"emoji": r.emoji, "count": r.count})
    return by_msg


async def get_server_wrapped(session: AsyncSession, year: int) -> dict:
    """Compute the complete Server-Wide Wrapped dataset for ``year``."""
    start, end = wrapped_year_bounds(year)
    prev_start, prev_end = wrapped_year_bounds(year - 1)
    pacific_time = func.timezone("US/Pacific", Message.created_at)

    # 1. Core overview totals
    overview_stmt = (
        select(
            func.count(Message.id).label("total_messages"),
            func.coalesce(func.sum(Message.content_length), 0).label("total_chars"),
            func.count(func.distinct(Message.author_id)).label("active_members"),
            func.count(func.distinct(Message.channel_id)).label("active_channels"),
            func.coalesce(func.sum(Message.reaction_count), 0).label("total_reactions"),
            func.coalesce(func.sum(Message.attachment_count), 0).label(
                "total_attachments"
            ),
            func.coalesce(func.sum(Message.emoji_count), 0).label("total_emoji"),
            func.coalesce(func.sum(Message.mention_count), 0).label("total_mentions"),
            func.count(Message.reply_to_message_id).label("explicit_replies"),
        )
        .join(Member, Message.author_id == Member.id)
        .where(
            Member.is_bot.is_(False),
            Message.created_at >= start,
            Message.created_at < end,
        )
    )
    ov = (await session.execute(overview_stmt)).one()
    total_messages = ov.total_messages or 0

    prev_year_messages = (
        await session.scalar(
            select(func.count(Message.id))
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= prev_start,
                Message.created_at < prev_end,
            )
        )
        or 0
    )

    # Newcomers & departed in year
    newcomer_rows = (
        await session.execute(
            select(
                Member.id,
                Member.username,
                Member.display_name,
                Member.avatar_url,
                Member.joined_at,
            )
            .where(
                Member.is_bot.is_(False),
                Member.joined_at.isnot(None),
                Member.joined_at >= start,
                Member.joined_at < end,
            )
            .order_by(Member.joined_at.asc())
        )
    ).all()
    newcomers = [
        {
            "id": str(r.id),
            "display_name": r.display_name or r.username,
            "avatar_url": r.avatar_url,
            "joined_at": r.joined_at.astimezone(WRAPPED_TZ).strftime("%b %d"),
        }
        for r in newcomer_rows
    ]

    departed_count = (
        await session.scalar(
            select(func.count(Member.id)).where(
                Member.is_bot.is_(False),
                Member.departed_at.isnot(None),
                Member.departed_at >= start,
                Member.departed_at < end,
            )
        )
        or 0
    )

    # 2. Monthly, hourly, day-of-week, and daily rhythms
    month_col = func.extract("month", pacific_time).label("m")
    month_rows = (
        await session.execute(
            select(month_col, func.count(Message.id).label("cnt"))
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(month_col)
        )
    ).all()
    month_map = {int(r.m): r.cnt for r in month_rows}
    monthly_activity = [
        {
            "month": idx + 1,
            "label": MONTH_NAMES[idx],
            "count": month_map.get(idx + 1, 0),
        }
        for idx in range(12)
    ]
    busiest_month = (
        max(monthly_activity, key=lambda x: x["count"]) if total_messages else None
    )
    active_months = [m for m in monthly_activity if m["count"] > 0]
    quietest_month = (
        min(active_months, key=lambda x: x["count"]) if len(active_months) > 1 else None
    )

    hour_col = func.extract("hour", pacific_time).label("h")
    hour_rows = (
        await session.execute(
            select(hour_col, func.count(Message.id).label("cnt"))
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(hour_col)
        )
    ).all()
    hour_map = {int(r.h): r.cnt for r in hour_rows}
    hourly_activity = [
        {"hour": h, "label": format_hour_label(h), "count": hour_map.get(h, 0)}
        for h in range(24)
    ]
    peak_hour = (
        max(hourly_activity, key=lambda x: x["count"]) if total_messages else None
    )
    night_msgs = sum(hour_map.get(h, 0) for h in range(0, 5))
    night_owl_pct = (
        round(night_msgs / total_messages * 100, 1) if total_messages else 0.0
    )

    dow_col = func.extract("dow", pacific_time).label("d")
    dow_rows = (
        await session.execute(
            select(dow_col, func.count(Message.id).label("cnt"))
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(dow_col)
        )
    ).all()
    peak_dow = None
    if dow_rows:
        best_dow = max(dow_rows, key=lambda r: r.cnt)
        peak_dow = {"day": DOW_NAMES[int(best_dow.d)], "count": best_dow.cnt}

    # Daily counts for active days, streak, and busiest day
    day_col = func.date(pacific_time).label("day")
    day_rows = (
        await session.execute(
            select(day_col, func.count(Message.id).label("cnt"))
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(day_col)
            .order_by(day_col)
        )
    ).all()
    active_days = len(day_rows)
    streak_days, streak_start, streak_end = compute_longest_streak(
        r.day for r in day_rows if r.day is not None
    )

    busiest_day = None
    if day_rows:
        top_day_row = max(day_rows, key=lambda r: r.cnt)
        top_day_ch = (
            await session.execute(
                select(Channel.name, func.count(Message.id).label("cnt"))
                .join(Message, Message.channel_id == Channel.id)
                .join(Member, Message.author_id == Member.id)
                .where(
                    Member.is_bot.is_(False),
                    Message.created_at >= start,
                    Message.created_at < end,
                    func.date(pacific_time) == top_day_row.day,
                )
                .group_by(Channel.id)
                .order_by(literal_column("cnt").desc())
                .limit(1)
            )
        ).first()
        busiest_day = {
            "date": top_day_row.day.isoformat(),
            "label": top_day_row.day.strftime("%B %d, %Y"),
            "count": top_day_row.cnt,
            "top_channel": top_day_ch.name if top_day_ch else None,
        }

    # 3. Channels & threads
    ch_rows = (
        await session.execute(
            select(
                Channel.id,
                Channel.name,
                Channel.type,
                Channel.parent_id,
                func.count(Message.id).label("cnt"),
            )
            .join(Message, Message.channel_id == Channel.id)
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(Channel.id)
            .order_by(literal_column("cnt").desc())
        )
    ).all()

    all_channels = [
        {
            "id": str(r.id),
            "name": r.name,
            "type": r.type,
            "is_thread": r.parent_id is not None or "thread" in (r.type or ""),
            "count": r.cnt,
            "share_pct": round(r.cnt / total_messages * 100, 1)
            if total_messages
            else 0.0,
        }
        for r in ch_rows
    ]
    top_channels = [c for c in all_channels if not c["is_thread"]][:5]
    if not top_channels:
        top_channels = all_channels[:5]
    top_threads = [c for c in all_channels if c["is_thread"]][:4]
    non_thread_channels = [c for c in all_channels if not c["is_thread"]]
    quietest_channel = non_thread_channels[-1] if len(non_thread_channels) > 1 else None

    # 4. Top chatters & rising stars
    chatter_rows = (
        await session.execute(
            select(
                Member.id,
                Member.username,
                Member.display_name,
                Member.avatar_url,
                Member.departed_at,
                func.count(Message.id).label("cnt"),
            )
            .join(Message, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(Member.id)
            .order_by(literal_column("cnt").desc())
            .limit(8)
        )
    ).all()
    top_chatters = [
        {
            "id": str(r.id),
            "display_name": r.display_name or r.username,
            "avatar_url": r.avatar_url,
            "departed": r.departed_at is not None,
            "count": r.cnt,
            "share_pct": round(r.cnt / total_messages * 100, 1)
            if total_messages
            else 0.0,
        }
        for r in chatter_rows
    ]

    # 5. Enriched Hall of Fame: reactions, funniest member, longest msg, mentions
    top_reacted_rows = (
        await session.execute(
            select(
                Message.id,
                Message.content,
                Message.reaction_count,
                Message.created_at,
                Message.has_attachments,
                Member.id.label("author_id"),
                Member.username,
                Member.display_name,
                Member.avatar_url,
                Channel.name.label("channel_name"),
            )
            .join(Member, Message.author_id == Member.id)
            .join(Channel, Message.channel_id == Channel.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
                Message.reaction_count > 0,
            )
            .order_by(Message.reaction_count.desc(), Message.created_at.desc())
            .limit(3)
        )
    ).all()
    breakdowns = await _fetch_reaction_breakdowns(
        session, [r.id for r in top_reacted_rows]
    )
    most_reacted_messages = [
        {
            "id": str(r.id),
            "content": truncate_snippet(r.content, 200)
            or ("[Attachment]" if r.has_attachments else "[Media / Embed]"),
            "author_name": r.display_name or r.username,
            "author_avatar": r.avatar_url,
            "channel_name": r.channel_name,
            "date": r.created_at.astimezone(WRAPPED_TZ).strftime("%b %d, %Y"),
            "reaction_count": r.reaction_count,
            "reactions": breakdowns.get(r.id, [])[:5],
        }
        for r in top_reacted_rows
    ]

    top_reaction_emoji_rows = (
        await session.execute(
            select(
                MessageReaction.emoji,
                func.sum(MessageReaction.count).label("cnt"),
            )
            .join(Message, MessageReaction.message_id == Message.id)
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(MessageReaction.emoji)
            .order_by(literal_column("cnt").desc())
            .limit(8)
        )
    ).all()
    top_reaction_emoji = [
        {"emoji": r.emoji, "count": int(r.cnt)} for r in top_reaction_emoji_rows
    ]

    # Funniest member (most laugh reactions received)
    laugh_rows = (
        await session.execute(
            select(
                Message.author_id,
                MessageReaction.emoji,
                func.sum(MessageReaction.count).label("cnt"),
            )
            .join(Message, MessageReaction.message_id == Message.id)
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(Message.author_id, MessageReaction.emoji)
        )
    ).all()
    laugh_totals: Counter[int] = Counter()
    for r in laugh_rows:
        if _is_laugh_emoji(r.emoji):
            laugh_totals[r.author_id] += int(r.cnt)
    funniest_member = None
    if laugh_totals:
        top_funny_id, top_funny_cnt = laugh_totals.most_common(1)[0]
        fmap = await _fetch_member_map(session, [top_funny_id])
        if top_funny_id in fmap:
            funniest_member = {**fmap[top_funny_id], "count": top_funny_cnt}

    # Longest message of the year
    longest_row = (
        await session.execute(
            select(
                Message.content,
                Message.content_length,
                Message.created_at,
                Member.username,
                Member.display_name,
                Member.avatar_url,
                Channel.name.label("channel_name"),
            )
            .join(Member, Message.author_id == Member.id)
            .join(Channel, Message.channel_id == Channel.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
                Message.content_length > 0,
            )
            .order_by(Message.content_length.desc())
            .limit(1)
        )
    ).first()
    longest_message = (
        {
            "author_name": longest_row.display_name or longest_row.username,
            "author_avatar": longest_row.avatar_url,
            "channel_name": longest_row.channel_name,
            "length": longest_row.content_length,
            "date": longest_row.created_at.astimezone(WRAPPED_TZ).strftime("%b %d"),
            "snippet": truncate_snippet(longest_row.content, 160),
        }
        if longest_row
        else None
    )

    # Mentions: most pinged & biggest pinger
    most_pinged_rows = (
        await session.execute(
            select(
                MessageMention.mentioned_member_id,
                func.count(MessageMention.message_id).label("cnt"),
            )
            .join(Message, MessageMention.message_id == Message.id)
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
                MessageMention.mentioned_member_id != Message.author_id,
            )
            .group_by(MessageMention.mentioned_member_id)
            .order_by(literal_column("cnt").desc())
            .limit(5)
        )
    ).all()
    pinged_map = await _fetch_member_map(
        session, [r.mentioned_member_id for r in most_pinged_rows]
    )
    most_pinged = [
        {**pinged_map[r.mentioned_member_id], "count": r.cnt}
        for r in most_pinged_rows
        if r.mentioned_member_id in pinged_map
    ][:3]

    biggest_pinger_row = (
        await session.execute(
            select(
                Message.author_id,
                func.count(MessageMention.mentioned_member_id).label("cnt"),
            )
            .join(MessageMention, MessageMention.message_id == Message.id)
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
                MessageMention.mentioned_member_id != Message.author_id,
            )
            .group_by(Message.author_id)
            .order_by(literal_column("cnt").desc())
            .limit(1)
        )
    ).first()
    biggest_pinger = None
    if biggest_pinger_row:
        pmap = await _fetch_member_map(session, [biggest_pinger_row.author_id])
        if biggest_pinger_row.author_id in pmap:
            biggest_pinger = {
                **pmap[biggest_pinger_row.author_id],
                "count": biggest_pinger_row.cnt,
            }

    # Explicit reply pairs
    explicit_reply_rows = (
        await session.execute(
            select(
                Message.author_id,
                Message.reply_to_author_id,
                func.count(Message.id).label("cnt"),
            )
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
                Message.reply_to_author_id.isnot(None),
                Message.reply_to_author_id != Message.author_id,
            )
            .group_by(Message.author_id, Message.reply_to_author_id)
        )
    ).all()
    explicit_pair_counter: Counter[tuple[int, int]] = Counter()
    for r in explicit_reply_rows:
        pair = (
            min(r.author_id, r.reply_to_author_id),
            max(r.author_id, r.reply_to_author_id),
        )
        explicit_pair_counter[pair] += r.cnt

    # 6. Year-scoped awards (SQL)
    awards: list[dict] = []

    async def _add_sql_award(title: str, icon: str, stmt, fmt_detail) -> None:
        row = (await session.execute(stmt)).first()
        if not row or not row.val:
            return
        amap = await _fetch_member_map(session, [row.author_id])
        if row.author_id not in amap:
            return
        m = amap[row.author_id]
        awards.append(
            {
                "title": title,
                "icon": icon,
                "member_name": m["display_name"],
                "member_avatar": m["avatar_url"],
                "detail": fmt_detail(row.val),
            }
        )

    base_where = [
        Member.is_bot.is_(False),
        Message.created_at >= start,
        Message.created_at < end,
    ]
    await _add_sql_award(
        "Night Owl",
        "🦉",
        select(Message.author_id, func.count(Message.id).label("val"))
        .join(Member, Message.author_id == Member.id)
        .where(*base_where, func.extract("hour", pacific_time).between(0, 4))
        .group_by(Message.author_id)
        .order_by(literal_column("val").desc())
        .limit(1),
        lambda v: f"{v:,} messages between 12–4 AM",
    )
    await _add_sql_award(
        "Early Bird",
        "🌅",
        select(Message.author_id, func.count(Message.id).label("val"))
        .join(Member, Message.author_id == Member.id)
        .where(*base_where, func.extract("hour", pacific_time).between(5, 9))
        .group_by(Message.author_id)
        .order_by(literal_column("val").desc())
        .limit(1),
        lambda v: f"{v:,} messages between 5–9 AM",
    )
    await _add_sql_award(
        "Emoji Monarch",
        "👑",
        select(Message.author_id, func.sum(Message.emoji_count).label("val"))
        .join(Member, Message.author_id == Member.id)
        .where(*base_where)
        .group_by(Message.author_id)
        .order_by(literal_column("val").desc())
        .limit(1),
        lambda v: f"{int(v):,} emoji used",
    )
    await _add_sql_award(
        "Novelist",
        "📖",
        select(
            Message.author_id,
            func.round(func.avg(Message.content_length)).label("val"),
        )
        .join(Member, Message.author_id == Member.id)
        .where(*base_where)
        .group_by(Message.author_id)
        .having(func.count(Message.id) >= 25)
        .order_by(literal_column("val").desc())
        .limit(1),
        lambda v: f"Avg {int(v)} chars per message",
    )
    await _add_sql_award(
        "Attachment Pro",
        "📎",
        select(Message.author_id, func.sum(Message.attachment_count).label("val"))
        .join(Member, Message.author_id == Member.id)
        .where(*base_where, Message.attachment_count > 0)
        .group_by(Message.author_id)
        .order_by(literal_column("val").desc())
        .limit(1),
        lambda v: f"{int(v):,} attachments shared",
    )
    await _add_sql_award(
        "Perfectionist",
        "✏️",
        select(Message.author_id, func.count(Message.id).label("val"))
        .join(Member, Message.author_id == Member.id)
        .where(*base_where, Message.edited_at.isnot(None))
        .group_by(Message.author_id)
        .order_by(literal_column("val").desc())
        .limit(1),
        lambda v: f"{v:,} messages edited",
    )
    await _add_sql_award(
        "Crowd Favorite",
        "🔥",
        select(Message.author_id, func.sum(Message.reaction_count).label("val"))
        .join(Member, Message.author_id == Member.id)
        .where(*base_where, Message.reaction_count > 0)
        .group_by(Message.author_id)
        .order_by(literal_column("val").desc())
        .limit(1),
        lambda v: f"{int(v):,} reactions received",
    )

    # 7. Full-year text pass: words, emoji, links, catchphrases, brainrot, flow
    msg_rows = (
        await session.execute(
            select(
                Message.author_id,
                Message.channel_id,
                Message.created_at,
                Message.content,
            )
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .order_by(Message.channel_id, Message.created_at.asc())
            .limit(TEXT_SCAN_LIMIT)
        )
    ).all()

    word_counter: Counter[str] = Counter()
    emoji_counter: Counter[str] = Counter()
    domain_counter: Counter[str] = Counter()
    profanity_by_user: Counter[int] = Counter()
    brainrot_by_user: Counter[int] = Counter()
    brainrot_terms: Counter[str] = Counter()
    flow_pair_counter: Counter[tuple[int, int]] = Counter()
    response_times: dict[int, list[float]] = {}
    total_words = 0
    total_links = 0

    profanity_words = settings.load_profanity_words()
    brainrot_matching = _prepare_brainrot_matching()
    gap = timedelta(minutes=5)
    prev = None

    content_rows_for_phrases = []
    for row in msg_rows:
        if (
            prev
            and prev.channel_id == row.channel_id
            and prev.author_id != row.author_id
            and (row.created_at - prev.created_at) <= gap
        ):
            pair = (
                min(prev.author_id, row.author_id),
                max(prev.author_id, row.author_id),
            )
            flow_pair_counter[pair] += 1
            delta_s = (row.created_at - prev.created_at).total_seconds()
            response_times.setdefault(row.author_id, []).append(delta_s)
        prev = row

        content = row.content or ""
        if not content:
            continue
        content_rows_for_phrases.append(row)

        domains = extract_domains(content)
        if domains:
            total_links += len(domains)
            domain_counter.update(domains)

        emojis = EMOJI_PATTERN.findall(content)
        if emojis:
            emoji_counter.update(emojis)

        cleaned = _clean_content(content.lower())
        words = WORD_PATTERN.findall(cleaned)
        total_words += len(words)
        word_counter.update(w for w in words if not _is_filtered_word(w))

        if profanity_words:
            p_hits = sum(1 for w in words if w in profanity_words)
            if p_hits:
                profanity_by_user[row.author_id] += p_hits

        if brainrot_matching is not None:
            single_pattern, multi_phrases = brainrot_matching
            b_hits, b_terms = _count_brainrot_in_message(
                _normalize_for_brainrot(content), single_pattern, multi_phrases
            )
            if b_hits:
                brainrot_by_user[row.author_id] += b_hits
                brainrot_terms.update(b_terms)

    # Fastest responder award
    fast_candidates = [
        (uid, sum(times) / len(times), len(times))
        for uid, times in response_times.items()
        if len(times) >= 5
    ]
    if fast_candidates:
        fast_candidates.sort(key=lambda x: x[1])
        fast_uid, fast_avg, _ = fast_candidates[0]
        fmap = await _fetch_member_map(session, [fast_uid])
        if fast_uid in fmap:
            awards.append(
                {
                    "title": "Speed Demon",
                    "icon": "⚡",
                    "member_name": fmap[fast_uid]["display_name"],
                    "member_avatar": fmap[fast_uid]["avatar_url"],
                    "detail": f"Avg {round(fast_avg, 1)}s reply time",
                }
            )

    # Catchphrases
    top_catchphrases: list[dict] = []
    if content_rows_for_phrases:
        p_stats = _accumulate_phrase_stats(content_rows_for_phrases[:30_000])
        _prune_phrase_stats(*p_stats, min_uses=5, min_users=2)
        cp_res = _build_catchphrase_result(*p_stats, min_uses=5, min_users=2, limit=6)
        top_catchphrases = cp_res["phrases"]

    # Chat soulmates: prefer explicit replies if available, else consecutive flow
    soulmates_source = "replies" if explicit_pair_counter else "conversation_flow"
    chosen_pairs = (
        explicit_pair_counter.most_common(5)
        if explicit_pair_counter
        else flow_pair_counter.most_common(5)
    )
    pair_ids = [uid for pair, _ in chosen_pairs for uid in pair]
    pair_map = await _fetch_member_map(session, pair_ids)
    chat_soulmates = [
        {
            "member_a": pair_map[a],
            "member_b": pair_map[b],
            "count": cnt,
        }
        for (a, b), cnt in chosen_pairs
        if a in pair_map and b in pair_map
    ]

    # Champions for brainrot & profanity
    brainrot_champion = None
    if brainrot_by_user:
        b_uid, b_cnt = brainrot_by_user.most_common(1)[0]
        bmap = await _fetch_member_map(session, [b_uid])
        if b_uid in bmap:
            brainrot_champion = {**bmap[b_uid], "count": b_cnt}

    profanity_champion = None
    if profanity_by_user:
        p_uid, p_cnt = profanity_by_user.most_common(1)[0]
        pmap = await _fetch_member_map(session, [p_uid])
        if p_uid in pmap:
            profanity_champion = {**pmap[p_uid], "count": p_cnt}

    result = {
        "scope": "server",
        "year": year,
        "overview": {
            "total_messages": total_messages,
            "prev_year_messages": prev_year_messages,
            "yoy_delta_pct": pct_delta(total_messages, prev_year_messages),
            "total_words": total_words,
            "total_chars": int(ov.total_chars or 0),
            "active_members": ov.active_members or 0,
            "active_channels": ov.active_channels or 0,
            "active_days": active_days,
            "avg_messages_per_day": round(total_messages / max(1, active_days), 1)
            if total_messages
            else 0.0,
            "longest_streak_days": streak_days,
            "longest_streak_start": streak_start,
            "longest_streak_end": streak_end,
            "total_reactions": int(ov.total_reactions or 0),
            "total_attachments": int(ov.total_attachments or 0),
            "total_emoji": int(ov.total_emoji or 0),
            "total_mentions": int(ov.total_mentions or 0),
            "total_links": total_links,
            "newcomers_count": len(newcomers),
            "newcomers": newcomers[:6],
            "departed_count": departed_count,
        },
        "rhythm": {
            "monthly_activity": monthly_activity,
            "busiest_month": busiest_month,
            "quietest_month": quietest_month,
            "busiest_day": busiest_day,
            "hourly_activity": hourly_activity,
            "peak_hour": peak_hour,
            "peak_day_of_week": peak_dow,
            "night_owl_pct": night_owl_pct,
        },
        "channels": {
            "top_channels": top_channels,
            "top_threads": top_threads,
            "quietest_channel": quietest_channel,
        },
        "people": {
            "top_chatters": top_chatters,
        },
        "language": {
            "top_words": [
                {"word": w, "count": c} for w, c in word_counter.most_common(10)
            ],
            "top_emoji": [
                {"emoji": e, "count": c} for e, c in emoji_counter.most_common(8)
            ],
            "top_reaction_emoji": top_reaction_emoji,
            "top_catchphrases": top_catchphrases,
            "brainrot_champion": brainrot_champion,
            "brainrot_total_hits": sum(brainrot_by_user.values()),
            "top_brainrot_terms": [
                {"term": t, "count": c} for t, c in brainrot_terms.most_common(5)
            ],
            "profanity_champion": profanity_champion,
            "profanity_total_hits": sum(profanity_by_user.values()),
        },
        "hall_of_fame": {
            "most_reacted_messages": most_reacted_messages,
            "funniest_member": funniest_member,
            "longest_message": longest_message,
            "top_domains": [
                {"domain": d, "count": c} for d, c in domain_counter.most_common(6)
            ],
        },
        "connections": {
            "soulmates_source": soulmates_source,
            "chat_soulmates": chat_soulmates,
            "most_pinged": most_pinged,
            "biggest_pinger": biggest_pinger,
        },
        "awards": awards,
        "enrichment": {
            "has_reactions": int(ov.total_reactions or 0) > 0,
            "has_mentions": int(ov.total_mentions or 0) > 0,
            "has_replies": int(ov.explicit_replies or 0) > 0,
            "has_threads": len(top_threads) > 0,
        },
    }
    result["persona"] = compute_server_persona(
        {
            "total_messages": total_messages,
            "peak_hour": peak_hour,
            "night_owl_pct": night_owl_pct,
            "total_reactions": int(ov.total_reactions or 0),
            "brainrot_total_hits": sum(brainrot_by_user.values()),
            "total_attachments": int(ov.total_attachments or 0),
        }
    )
    return result


async def get_member_wrapped(
    session: AsyncSession, member_id: int, year: int
) -> dict | None:
    """Compute a personalized Wrapped dataset for ``member_id`` in ``year``."""
    member_row = (
        await session.execute(
            select(
                Member.id,
                Member.username,
                Member.display_name,
                Member.avatar_url,
                Member.joined_at,
                Member.departed_at,
                Member.is_bot,
            ).where(Member.id == member_id)
        )
    ).first()
    if member_row is None or member_row.is_bot:
        return None

    start, end = wrapped_year_bounds(year)
    prev_start, prev_end = wrapped_year_bounds(year - 1)
    pacific_time = func.timezone("US/Pacific", Message.created_at)

    # Server totals + ranking for percentile context
    rank_rows = (
        await session.execute(
            select(Message.author_id, func.count(Message.id).label("cnt"))
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(Message.author_id)
            .order_by(literal_column("cnt").desc())
        )
    ).all()
    server_total_messages = sum(r.cnt for r in rank_rows)
    active_members_total = len(rank_rows)
    rank = None
    total_messages = 0
    for idx, r in enumerate(rank_rows, start=1):
        if r.author_id == member_id:
            rank = idx
            total_messages = r.cnt
            break
    percentile = (
        round(rank / active_members_total * 100, 1)
        if rank and active_members_total
        else None
    )

    prev_year_messages = (
        await session.scalar(
            select(func.count(Message.id)).where(
                Message.author_id == member_id,
                Message.created_at >= prev_start,
                Message.created_at < prev_end,
            )
        )
        or 0
    )

    # Core member totals
    ov = (
        await session.execute(
            select(
                func.coalesce(func.sum(Message.content_length), 0).label("total_chars"),
                func.coalesce(func.avg(Message.content_length), 0).label("avg_len"),
                func.coalesce(func.sum(Message.reaction_count), 0).label(
                    "reactions_received"
                ),
                func.coalesce(func.sum(Message.attachment_count), 0).label(
                    "attachments"
                ),
                func.coalesce(func.sum(Message.emoji_count), 0).label("emoji_used"),
                func.count(Message.edited_at).label("edited"),
            ).where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
        )
    ).one()

    # Monthly, hourly, dow, daily
    month_col = func.extract("month", pacific_time).label("m")
    month_rows = (
        await session.execute(
            select(month_col, func.count(Message.id).label("cnt"))
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(month_col)
        )
    ).all()
    month_map = {int(r.m): r.cnt for r in month_rows}
    monthly_activity = [
        {
            "month": idx + 1,
            "label": MONTH_NAMES[idx],
            "count": month_map.get(idx + 1, 0),
        }
        for idx in range(12)
    ]
    busiest_month = (
        max(monthly_activity, key=lambda x: x["count"]) if total_messages else None
    )

    hour_col = func.extract("hour", pacific_time).label("h")
    hour_rows = (
        await session.execute(
            select(hour_col, func.count(Message.id).label("cnt"))
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(hour_col)
        )
    ).all()
    hour_map = {int(r.h): r.cnt for r in hour_rows}
    hourly_activity = [
        {"hour": h, "label": format_hour_label(h), "count": hour_map.get(h, 0)}
        for h in range(24)
    ]
    peak_hour = (
        max(hourly_activity, key=lambda x: x["count"]) if total_messages else None
    )
    night_msgs = sum(hour_map.get(h, 0) for h in range(0, 5))
    night_owl_pct = (
        round(night_msgs / total_messages * 100, 1) if total_messages else 0.0
    )

    dow_col = func.extract("dow", pacific_time).label("d")
    dow_rows = (
        await session.execute(
            select(dow_col, func.count(Message.id).label("cnt"))
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(dow_col)
        )
    ).all()
    peak_dow = None
    if dow_rows:
        best_dow = max(dow_rows, key=lambda r: r.cnt)
        peak_dow = {"day": DOW_NAMES[int(best_dow.d)], "count": best_dow.cnt}

    day_col = func.date(pacific_time).label("day")
    day_rows = (
        await session.execute(
            select(day_col, func.count(Message.id).label("cnt"))
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(day_col)
            .order_by(day_col)
        )
    ).all()
    active_days = len(day_rows)
    streak_days, streak_start, streak_end = compute_longest_streak(
        r.day for r in day_rows if r.day is not None
    )
    busiest_day = None
    if day_rows:
        top_day = max(day_rows, key=lambda r: r.cnt)
        busiest_day = {
            "date": top_day.day.isoformat(),
            "label": top_day.day.strftime("%B %d, %Y"),
            "count": top_day.cnt,
        }

    # Channels
    ch_rows = (
        await session.execute(
            select(
                Channel.id,
                Channel.name,
                Channel.type,
                Channel.parent_id,
                func.count(Message.id).label("cnt"),
            )
            .join(Message, Message.channel_id == Channel.id)
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(Channel.id)
            .order_by(literal_column("cnt").desc())
        )
    ).all()
    top_channels = [
        {
            "id": str(r.id),
            "name": r.name,
            "is_thread": r.parent_id is not None or "thread" in (r.type or ""),
            "count": r.cnt,
            "share_pct": round(r.cnt / total_messages * 100, 1)
            if total_messages
            else 0.0,
        }
        for r in ch_rows[:5]
    ]

    # First message of the year & longest message
    first_msg_row = (
        await session.execute(
            select(Message.content, Message.created_at, Channel.name.label("ch"))
            .join(Channel, Message.channel_id == Channel.id)
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .order_by(Message.created_at.asc())
            .limit(1)
        )
    ).first()
    first_message = (
        {
            "date": first_msg_row.created_at.astimezone(WRAPPED_TZ).strftime(
                "%b %d, %I:%M %p"
            ),
            "channel_name": first_msg_row.ch,
            "snippet": truncate_snippet(first_msg_row.content, 140) or "[Media]",
        }
        if first_msg_row
        else None
    )

    longest_row = (
        await session.execute(
            select(
                Message.content,
                Message.content_length,
                Message.created_at,
                Channel.name.label("ch"),
            )
            .join(Channel, Message.channel_id == Channel.id)
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
                Message.content_length > 0,
            )
            .order_by(Message.content_length.desc())
            .limit(1)
        )
    ).first()
    longest_message = (
        {
            "channel_name": longest_row.ch,
            "length": longest_row.content_length,
            "date": longest_row.created_at.astimezone(WRAPPED_TZ).strftime("%b %d"),
            "snippet": truncate_snippet(longest_row.content, 160),
        }
        if longest_row
        else None
    )

    # Reactions received: top emojis & single most-reacted message
    top_rx_rows = (
        await session.execute(
            select(
                MessageReaction.emoji,
                func.sum(MessageReaction.count).label("cnt"),
            )
            .join(Message, MessageReaction.message_id == Message.id)
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(MessageReaction.emoji)
            .order_by(literal_column("cnt").desc())
            .limit(6)
        )
    ).all()
    top_reactions_received = [
        {"emoji": r.emoji, "count": int(r.cnt)} for r in top_rx_rows
    ]

    best_msg_row = (
        await session.execute(
            select(
                Message.id,
                Message.content,
                Message.reaction_count,
                Message.created_at,
                Message.has_attachments,
                Channel.name.label("ch"),
            )
            .join(Channel, Message.channel_id == Channel.id)
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
                Message.reaction_count > 0,
            )
            .order_by(Message.reaction_count.desc(), Message.created_at.desc())
            .limit(1)
        )
    ).first()
    most_reacted_message = None
    if best_msg_row:
        rx_map = await _fetch_reaction_breakdowns(session, [best_msg_row.id])
        most_reacted_message = {
            "id": str(best_msg_row.id),
            "content": truncate_snippet(best_msg_row.content, 200)
            or ("[Attachment]" if best_msg_row.has_attachments else "[Media / Embed]"),
            "channel_name": best_msg_row.ch,
            "date": best_msg_row.created_at.astimezone(WRAPPED_TZ).strftime(
                "%b %d, %Y"
            ),
            "reaction_count": best_msg_row.reaction_count,
            "reactions": rx_map.get(best_msg_row.id, [])[:5],
        }

    # Inner circle: explicit replies (sent + received) and mentions (sent + received)
    buddy_counter: Counter[int] = Counter()
    replies_sent_rows = (
        await session.execute(
            select(Message.reply_to_author_id, func.count(Message.id).label("cnt"))
            .where(
                Message.author_id == member_id,
                Message.created_at >= start,
                Message.created_at < end,
                Message.reply_to_author_id.isnot(None),
                Message.reply_to_author_id != member_id,
            )
            .group_by(Message.reply_to_author_id)
        )
    ).all()
    for r in replies_sent_rows:
        buddy_counter[r.reply_to_author_id] += r.cnt

    replies_recv_rows = (
        await session.execute(
            select(Message.author_id, func.count(Message.id).label("cnt"))
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                Message.reply_to_author_id == member_id,
                Message.author_id != member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(Message.author_id)
        )
    ).all()
    for r in replies_recv_rows:
        buddy_counter[r.author_id] += r.cnt

    pinged_by_rows = (
        await session.execute(
            select(Message.author_id, func.count(Message.id).label("cnt"))
            .join(MessageMention, MessageMention.message_id == Message.id)
            .join(Member, Message.author_id == Member.id)
            .where(
                Member.is_bot.is_(False),
                MessageMention.mentioned_member_id == member_id,
                Message.author_id != member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(Message.author_id)
            .order_by(literal_column("cnt").desc())
            .limit(3)
        )
    ).all()

    you_pinged_rows = (
        await session.execute(
            select(
                MessageMention.mentioned_member_id,
                func.count(MessageMention.message_id).label("cnt"),
            )
            .join(Message, MessageMention.message_id == Message.id)
            .where(
                Message.author_id == member_id,
                MessageMention.mentioned_member_id != member_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(MessageMention.mentioned_member_id)
            .order_by(literal_column("cnt").desc())
            .limit(3)
        )
    ).all()

    # Fallback inner circle from consecutive-message flow if no explicit replies yet
    circle_source = "replies"
    if not buddy_counter and total_messages > 0:
        circle_source = "conversation_flow"
        flow_rows = (
            await session.execute(
                select(Message.author_id, Message.channel_id, Message.created_at)
                .join(Member, Message.author_id == Member.id)
                .where(
                    Member.is_bot.is_(False),
                    Message.created_at >= start,
                    Message.created_at < end,
                )
                .order_by(Message.channel_id, Message.created_at.asc())
                .limit(TEXT_SCAN_LIMIT)
            )
        ).all()
        gap = timedelta(minutes=5)
        prev = None
        for row in flow_rows:
            if (
                prev
                and prev.channel_id == row.channel_id
                and prev.author_id != row.author_id
                and (row.created_at - prev.created_at) <= gap
            ):
                if prev.author_id == member_id:
                    buddy_counter[row.author_id] += 1
                elif row.author_id == member_id:
                    buddy_counter[prev.author_id] += 1
            prev = row

    circle_ids = (
        [uid for uid, _ in buddy_counter.most_common(4)]
        + [r.author_id for r in pinged_by_rows]
        + [r.mentioned_member_id for r in you_pinged_rows]
    )
    circle_map = await _fetch_member_map(session, circle_ids)
    top_buddies = [
        {**circle_map[uid], "count": cnt}
        for uid, cnt in buddy_counter.most_common(4)
        if uid in circle_map
    ][:3]
    most_pinged_by = [
        {**circle_map[r.author_id], "count": r.cnt}
        for r in pinged_by_rows
        if r.author_id in circle_map
    ]
    most_pinged = [
        {**circle_map[r.mentioned_member_id], "count": r.cnt}
        for r in you_pinged_rows
        if r.mentioned_member_id in circle_map
    ]

    # Personal text pass: words, vocab, emoji, catchphrases, brainrot, domains
    user_msg_rows = (
        await session.execute(
            select(Message.content, Message.created_at, Message.author_id)
            .where(
                Message.author_id == member_id,
                Message.content.isnot(None),
                Message.created_at >= start,
                Message.created_at < end,
            )
            .order_by(Message.created_at.asc())
            .limit(TEXT_SCAN_LIMIT)
        )
    ).all()

    word_counter: Counter[str] = Counter()
    emoji_counter: Counter[str] = Counter()
    domain_counter: Counter[str] = Counter()
    profanity_counter: Counter[str] = Counter()
    brainrot_terms: Counter[str] = Counter()
    all_filtered_words: list[str] = []
    total_words = 0
    links_shared = 0
    brainrot_hits = 0

    profanity_words = settings.load_profanity_words()
    brainrot_matching = _prepare_brainrot_matching()

    for row in user_msg_rows:
        content = row.content or ""
        if not content:
            continue
        domains = extract_domains(content)
        if domains:
            links_shared += len(domains)
            domain_counter.update(domains)

        emojis = EMOJI_PATTERN.findall(content)
        if emojis:
            emoji_counter.update(emojis)

        cleaned = _clean_content(content.lower())
        words = WORD_PATTERN.findall(cleaned)
        total_words += len(words)
        filtered = [w for w in words if not _is_filtered_word(w)]
        word_counter.update(filtered)
        all_filtered_words.extend(filtered)

        if profanity_words:
            profanity_counter.update(w for w in words if w in profanity_words)

        if brainrot_matching is not None:
            single_pattern, multi_phrases = brainrot_matching
            b_hits, b_terms = _count_brainrot_in_message(
                _normalize_for_brainrot(content), single_pattern, multi_phrases
            )
            brainrot_hits += b_hits
            brainrot_terms.update(b_terms)

    unique_words = len(set(all_filtered_words))
    vocab_ttr = (
        round(unique_words / len(all_filtered_words), 3)
        if len(all_filtered_words) >= 10
        else 0.0
    )

    top_catchphrases: list[dict] = []
    if user_msg_rows:
        p_stats = _accumulate_phrase_stats(user_msg_rows[:15_000])
        _prune_phrase_stats(*p_stats, min_uses=3, min_users=1)
        cp_res = _build_catchphrase_result(
            *p_stats, min_uses=3, min_users=1, limit=4, include_unique_users=False
        )
        top_catchphrases = cp_res["phrases"]

    # Optional tie-ins from Member Timeline & Tier Lists
    year_status_row = (
        await session.execute(
            select(YearStatus.status, YearStatus.note).where(
                YearStatus.member_id == member_id,
                YearStatus.year == year,
            )
        )
    ).first()
    year_status = (
        {"status": year_status_row.status, "note": year_status_row.note}
        if year_status_row
        else None
    )

    tier_rows = (
        await session.execute(
            select(TierList.name, TierPlacement.tier)
            .join(TierPlacement, TierPlacement.tier_list_id == TierList.id)
            .where(TierPlacement.member_id == member_id)
            .order_by(TierList.name.asc())
        )
    ).all()
    tier_placements = [{"list_name": r.name, "tier": r.tier} for r in tier_rows]

    persona = compute_member_persona(
        {
            "total_messages": total_messages,
            "rank": rank,
            "percentile": percentile,
            "night_owl_pct": night_owl_pct,
            "avg_message_length": float(ov.avg_len or 0),
            "total_reactions_received": int(ov.reactions_received or 0),
            "brainrot_hits": brainrot_hits,
            "attachments_shared": int(ov.attachments or 0),
            "messages_edited": int(ov.edited or 0),
            "longest_streak_days": streak_days,
            "links_shared": links_shared,
        }
    )

    return {
        "scope": "member",
        "year": year,
        "member": {
            "id": str(member_row.id),
            "username": member_row.username,
            "display_name": member_row.display_name or member_row.username,
            "avatar_url": member_row.avatar_url,
            "joined_at": member_row.joined_at.astimezone(WRAPPED_TZ).strftime(
                "%b %d, %Y"
            )
            if member_row.joined_at
            else None,
            "departed": member_row.departed_at is not None,
        },
        "overview": {
            "total_messages": total_messages,
            "prev_year_messages": prev_year_messages,
            "yoy_delta_pct": pct_delta(total_messages, prev_year_messages),
            "rank": rank,
            "active_members_total": active_members_total,
            "percentile": percentile,
            "share_of_server_pct": round(
                total_messages / server_total_messages * 100, 1
            )
            if server_total_messages
            else 0.0,
            "total_words": total_words,
            "total_chars": int(ov.total_chars or 0),
            "avg_message_length": round(float(ov.avg_len or 0), 1),
            "active_days": active_days,
            "longest_streak_days": streak_days,
            "longest_streak_start": streak_start,
            "longest_streak_end": streak_end,
            "attachments_shared": int(ov.attachments or 0),
            "emoji_used": int(ov.emoji_used or 0),
            "messages_edited": int(ov.edited or 0),
            "links_shared": links_shared,
            "first_message": first_message,
        },
        "rhythm": {
            "monthly_activity": monthly_activity,
            "busiest_month": busiest_month,
            "busiest_day": busiest_day,
            "hourly_activity": hourly_activity,
            "peak_hour": peak_hour,
            "peak_day_of_week": peak_dow,
            "night_owl_pct": night_owl_pct,
        },
        "channels": {
            "top_channels": top_channels,
            "channels_visited": len(ch_rows),
        },
        "language": {
            "top_words": [
                {"word": w, "count": c} for w, c in word_counter.most_common(8)
            ],
            "unique_words": unique_words,
            "vocab_ttr": vocab_ttr,
            "top_emoji": [
                {"emoji": e, "count": c} for e, c in emoji_counter.most_common(6)
            ],
            "top_catchphrases": top_catchphrases,
            "brainrot_hits": brainrot_hits,
            "top_brainrot_terms": [
                {"term": t, "count": c} for t, c in brainrot_terms.most_common(4)
            ],
            "profanity_count": sum(profanity_counter.values()),
            "top_profanity_word": profanity_counter.most_common(1)[0][0]
            if profanity_counter
            else None,
            "top_domains": [
                {"domain": d, "count": c} for d, c in domain_counter.most_common(5)
            ],
        },
        "inner_circle": {
            "source": circle_source,
            "soulmate": top_buddies[0] if top_buddies else None,
            "top_buddies": top_buddies,
            "most_pinged_by": most_pinged_by,
            "most_pinged": most_pinged,
        },
        "hall_of_fame": {
            "total_reactions_received": int(ov.reactions_received or 0),
            "top_reactions_received": top_reactions_received,
            "most_reacted_message": most_reacted_message,
            "longest_message": longest_message,
        },
        "extras": {
            "year_status": year_status,
            "tier_placements": tier_placements,
        },
        "persona": persona,
    }
