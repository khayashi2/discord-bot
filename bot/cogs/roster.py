"""Cog that keeps the members table in sync with the server roster."""

import logging

import discord
from discord.ext import commands

from config import settings
from db.database import async_session
from db.operations import mark_departed, sync_roster, upsert_member

logger = logging.getLogger(__name__)


class Roster(commands.Cog):
    """Syncs the full member roster at startup and tracks joins and leaves."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    def _is_tracked(self, member: discord.Member) -> bool:
        """Return True for humans in the configured server."""
        return not member.bot and member.guild.id == settings.DISCORD_GUILD_ID

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Sync the whole roster (including lurkers) once the bot is ready."""
        guild = (
            self.bot.get_guild(settings.DISCORD_GUILD_ID)
            if settings.DISCORD_GUILD_ID
            else None
        )
        if guild is None:
            logger.warning(
                "Guild %s not found; skipping roster sync. Check DISCORD_GUILD_ID.",
                settings.DISCORD_GUILD_ID,
            )
            return

        try:
            if not guild.chunked:
                await guild.chunk()
            async with async_session() as session:
                synced, departed = await sync_roster(session, guild.members)
                await session.commit()
            logger.info(
                "Roster sync complete: %d members synced, %d marked departed",
                synced,
                departed,
            )
        except Exception:
            logger.exception("Roster sync failed")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Record a new (or returning) member."""
        if not self._is_tracked(member):
            return
        async with async_session() as session:
            await upsert_member(session, member)
            await session.commit()

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        """Mark a member as departed, keeping their history."""
        if not self._is_tracked(member):
            return
        async with async_session() as session:
            # Upsert first so someone who joined and left between syncs still
            # gets a row; it clears departed_at, then mark_departed sets it.
            await upsert_member(session, member)
            await mark_departed(session, member.id)
            await session.commit()


async def setup(bot: commands.Bot) -> None:
    """Register the Roster cog with the bot."""
    await bot.add_cog(Roster(bot))
