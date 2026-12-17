"""Historical message backfill script.

Fetches messages from a Discord guild's text channels (and threads/forum posts)
and upserts them into the database with enriched metadata (reactions, explicit
replies, mentions, and attachment counts). Designed to be run once or safely
re-run to enrich previously stored messages.

Examples:
    python -m scripts.backfill                 # full server history + threads
    python -m scripts.backfill --year 2026     # only 2026 (US/Pacific bounds)
    python -m scripts.backfill --no-threads    # skip threads and forum posts
"""

import argparse
import asyncio
import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import discord
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from config import settings
from db.database import async_session
from db.operations import (
    backfill_reply_authors,
    insert_message,
    sync_roster,
    upsert_channel,
    upsert_member,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

BATCH_SIZE = 500
BACKFILL_TZ = ZoneInfo("US/Pacific")


def year_utc_bounds(year: int) -> tuple[datetime, datetime]:
    """Return ``(start_utc, end_utc)`` covering ``year`` in US/Pacific time."""
    start = datetime(year, 1, 1, tzinfo=BACKFILL_TZ).astimezone(UTC)
    end = datetime(year + 1, 1, 1, tzinfo=BACKFILL_TZ).astimezone(UTC)
    return start, end


async def backfill_channel(
    session_factory: async_sessionmaker[AsyncSession],
    channel: discord.TextChannel | discord.Thread,
    *,
    after: datetime | None = None,
    before: datetime | None = None,
) -> int:
    """Fetch and persist messages from a single text channel or thread.

    Returns the number of non-bot messages processed.
    """
    count = 0
    history_kwargs: dict = {"limit": None, "oldest_first": True}
    if after is not None:
        history_kwargs["after"] = after
    if before is not None:
        history_kwargs["before"] = before

    async with session_factory() as session:
        await upsert_channel(session, channel)
        await session.commit()

        async for message in channel.history(**history_kwargs):
            if message.author.bot:
                continue

            await upsert_member(session, message.author)
            await insert_message(session, message)
            count += 1

            if count % BATCH_SIZE == 0:
                await session.commit()
                logger.info("  ... #%s: %d messages so far", channel.name, count)

        await session.commit()

    logger.info("Completed #%s: %d messages", channel.name, count)
    return count


async def collect_threads(guild: discord.Guild) -> list[discord.Thread]:
    """Return accessible active and archived public threads across the guild."""
    seen: dict[int, discord.Thread] = {}

    for thread in getattr(guild, "threads", []):
        if thread.permissions_for(guild.me).read_message_history:
            seen[thread.id] = thread

    parent_channels = list(getattr(guild, "text_channels", [])) + list(
        getattr(guild, "forums", [])
    )
    for parent in parent_channels:
        if not parent.permissions_for(guild.me).read_message_history:
            continue
        try:
            async for thread in parent.archived_threads(limit=None):
                seen.setdefault(thread.id, thread)
        except discord.Forbidden:
            logger.warning(
                "Skipping archived threads in #%s: missing permissions", parent.name
            )
        except discord.HTTPException as exc:
            logger.warning(
                "Skipping archived threads in #%s: HTTP error: %s", parent.name, exc
            )
        except Exception:
            logger.exception(
                "Unexpected error listing archived threads in #%s, skipping",
                parent.name,
            )

    return list(seen.values())


async def main(*, year: int | None = None, include_threads: bool = True) -> None:
    """Run the historical backfill."""
    after: datetime | None = None
    before: datetime | None = None
    if year is not None:
        after, before = year_utc_bounds(year)

    intents = discord.Intents.default()
    # Privileged intent: without it, Discord returns history with empty content
    intents.message_content = True
    # Privileged intent: populates guild.members for the roster sync
    intents.members = True
    client = discord.Client(intents=intents)

    backfill_done = False

    @client.event
    async def on_ready() -> None:
        nonlocal backfill_done
        if backfill_done:
            return
        backfill_done = True

        try:
            guild = client.get_guild(settings.DISCORD_GUILD_ID)
            if guild is None:
                logger.error(
                    "Guild %s not found. Check DISCORD_GUILD_ID.",
                    settings.DISCORD_GUILD_ID,
                )
                return

            text_channels = [
                ch
                for ch in guild.text_channels
                if ch.permissions_for(guild.me).read_message_history
            ]
            threads = await collect_threads(guild) if include_threads else []
            targets: list[discord.TextChannel | discord.Thread] = [
                *text_channels,
                *threads,
            ]
            scope = f"year {year}" if year is not None else "all history"
            logger.info(
                "Starting backfill (%s) for guild '%s' (%d text channels, %d threads)",
                scope,
                guild.name,
                len(text_channels),
                len(threads),
            )

            total = 0
            for channel in targets:
                try:
                    count = await backfill_channel(
                        async_session, channel, after=after, before=before
                    )
                    total += count
                except discord.Forbidden:
                    logger.warning("Skipping #%s: missing permissions", channel.name)
                except discord.HTTPException as exc:
                    logger.warning("Skipping #%s: HTTP error: %s", channel.name, exc)
                except Exception:
                    logger.exception("Unexpected error in #%s, skipping", channel.name)

            async with async_session() as session:
                resolved = await backfill_reply_authors(session)
                synced, departed = await sync_roster(session, guild.members)
                await session.commit()
            logger.info("Resolved reply authors for %d messages", resolved)
            logger.info(
                "Roster sync: %d members synced, %d marked departed", synced, departed
            )

            logger.info("Backfill complete. Total messages ingested: %d", total)
        finally:
            await client.close()

    await client.start(settings.DISCORD_TOKEN)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Backfill Discord message history into PostgreSQL."
    )
    parser.add_argument(
        "--year",
        type=int,
        default=None,
        help="Optional calendar year to backfill (US/Pacific bounds), e.g. 2026.",
    )
    parser.add_argument(
        "--no-threads",
        action="store_true",
        help="Skip active and archived threads/forum posts.",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = _parse_args()
    asyncio.run(main(year=args.year, include_threads=not args.no_threads))
