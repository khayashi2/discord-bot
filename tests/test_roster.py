"""Tests for the member roster cog."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.cogs.roster import Roster

GUILD_ID = 555


def _member(*, bot=False, guild_id=GUILD_ID, member_id=100):
    m = MagicMock()
    m.id = member_id
    m.bot = bot
    m.guild.id = guild_id
    return m


@pytest.fixture
def mocks():
    """Patch settings, the session factory, and the DB operations."""
    with (
        patch("bot.cogs.roster.settings") as settings,
        patch("bot.cogs.roster.async_session") as factory,
        patch("bot.cogs.roster.upsert_member", new=AsyncMock()) as upsert,
        patch("bot.cogs.roster.mark_departed", new=AsyncMock()) as depart,
        patch("bot.cogs.roster.sync_roster", new=AsyncMock()) as sync,
    ):
        settings.DISCORD_GUILD_ID = GUILD_ID
        session = AsyncMock()
        factory.return_value.__aenter__ = AsyncMock(return_value=session)
        factory.return_value.__aexit__ = AsyncMock(return_value=False)
        sync.return_value = (5, 1)
        yield MagicMock(
            settings=settings,
            factory=factory,
            session=session,
            upsert=upsert,
            depart=depart,
            sync=sync,
        )


class TestOnMemberJoin:
    @pytest.mark.asyncio
    async def test_ignores_bots(self, mocks):
        await Roster(MagicMock()).on_member_join(_member(bot=True))
        mocks.factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_ignores_other_guilds(self, mocks):
        await Roster(MagicMock()).on_member_join(_member(guild_id=999))
        mocks.factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_upserts_and_commits(self, mocks):
        member = _member()
        await Roster(MagicMock()).on_member_join(member)
        mocks.upsert.assert_awaited_once_with(mocks.session, member)
        mocks.session.commit.assert_awaited_once()


class TestOnMemberRemove:
    @pytest.mark.asyncio
    async def test_ignores_bots_and_other_guilds(self, mocks):
        cog = Roster(MagicMock())
        await cog.on_member_remove(_member(bot=True))
        await cog.on_member_remove(_member(guild_id=999))
        mocks.factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_upserts_marks_departed_and_commits(self, mocks):
        member = _member(member_id=42)
        await Roster(MagicMock()).on_member_remove(member)
        mocks.upsert.assert_awaited_once_with(mocks.session, member)
        mocks.depart.assert_awaited_once_with(mocks.session, 42)
        mocks.session.commit.assert_awaited_once()


class TestOnReady:
    @pytest.mark.asyncio
    async def test_guild_not_found_skips_sync(self, mocks):
        bot = MagicMock()
        bot.get_guild.return_value = None
        await Roster(bot).on_ready()
        mocks.factory.assert_not_called()
        mocks.sync.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unset_guild_id_skips_sync(self, mocks):
        mocks.settings.DISCORD_GUILD_ID = 0
        bot = MagicMock()
        await Roster(bot).on_ready()
        bot.get_guild.assert_not_called()
        mocks.factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_syncs_and_commits(self, mocks):
        guild = MagicMock()
        guild.chunked = False
        guild.chunk = AsyncMock()
        bot = MagicMock()
        bot.get_guild.return_value = guild
        await Roster(bot).on_ready()
        guild.chunk.assert_awaited_once()
        mocks.sync.assert_awaited_once_with(mocks.session, guild.members)
        mocks.session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_skips_chunk_when_already_chunked(self, mocks):
        guild = MagicMock()
        guild.chunked = True
        guild.chunk = AsyncMock()
        bot = MagicMock()
        bot.get_guild.return_value = guild
        await Roster(bot).on_ready()
        guild.chunk.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_swallows_sync_errors(self, mocks):
        guild = MagicMock()
        guild.chunked = True
        bot = MagicMock()
        bot.get_guild.return_value = guild
        mocks.sync.side_effect = RuntimeError("boom")
        await Roster(bot).on_ready()
        mocks.session.commit.assert_not_awaited()
