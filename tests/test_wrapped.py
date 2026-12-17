"""Tests for the 2026 Wrapped analytics engine and FastAPI endpoints."""

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from dashboard.app import app
from dashboard.wrapped import (
    compute_longest_streak,
    compute_member_persona,
    compute_server_persona,
    extract_domains,
    format_hour_label,
    pct_delta,
    truncate_snippet,
    wrapped_year_bounds,
)


class TestWrappedUtilities:
    def test_year_bounds_pacific_to_utc(self):
        start, end = wrapped_year_bounds(2026)
        # Jan 1 2026 00:00 PST == 08:00 UTC
        assert start == datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
        assert end == datetime(2027, 1, 1, 8, 0, tzinfo=UTC)

    def test_format_hour_label(self):
        assert format_hour_label(0) == "12 AM"
        assert format_hour_label(9) == "9 AM"
        assert format_hour_label(12) == "12 PM"
        assert format_hour_label(23) == "11 PM"

    def test_pct_delta(self):
        assert pct_delta(150, 100) == 50.0
        assert pct_delta(75, 100) == -25.0
        assert pct_delta(10, 0) is None

    def test_truncate_snippet(self):
        assert truncate_snippet("  hello   world  ", 50) == "hello world"
        short = truncate_snippet("a" * 30, 10)
        assert len(short) == 10
        assert short.endswith("…")

    def test_extract_domains_normalizes_and_filters(self):
        text = (
            "watch https://youtu.be/abc123 and https://fxtwitter.com/user/status/1 "
            "plus https://www.reddit.com/r/python and "
            "https://cdn.discordapp.com/attachments/1/2/img.png "
            "and https://open.spotify.com/track/xyz"
        )
        assert extract_domains(text) == [
            "youtube.com",
            "x.com",
            "reddit.com",
            "spotify.com",
        ]

    def test_compute_longest_streak(self):
        days = [
            date(2026, 1, 1),
            date(2026, 1, 2),
            date(2026, 1, 5),
            date(2026, 1, 6),
            date(2026, 1, 7),
            date(2026, 1, 8),
            date(2026, 1, 8),  # duplicate day
        ]
        length, start, end = compute_longest_streak(days)
        assert length == 4
        assert start == "2026-01-05"
        assert end == "2026-01-08"

    def test_compute_longest_streak_empty(self):
        assert compute_longest_streak([]) == (0, None, None)

    def test_server_persona_variants(self):
        empty = compute_server_persona({"total_messages": 0})
        assert empty["title"] == "The Silent Archive"

        night = compute_server_persona(
            {"total_messages": 1000, "night_owl_pct": 30.0, "peak_hour": {"hour": 1}}
        )
        assert "Late-Night" in night["title"]

        rx = compute_server_persona(
            {
                "total_messages": 500,
                "night_owl_pct": 5.0,
                "peak_hour": {"hour": 15},
                "total_reactions": 200,
            }
        )
        assert "Reaction" in rx["title"]

    def test_member_persona_variants(self):
        lurker = compute_member_persona({"total_messages": 0})
        assert lurker["title"] == "The Phantom Lurker"
        assert "Professional Lurker" in lurker["badges"]

        main_char = compute_member_persona(
            {
                "total_messages": 500,
                "rank": 1,
                "percentile": 2.0,
                "longest_streak_days": 35,
                "total_reactions_received": 120,
            }
        )
        assert main_char["title"] == "The Main Character"
        assert any("#1 Chatter" in b for b in main_char["badges"])
        assert any("35-Day Streak" in b for b in main_char["badges"])


class TestWrappedRoutes:
    @pytest.mark.asyncio
    async def test_wrapped_page_renders(self):
        mock_session = AsyncMock()
        with (
            patch("dashboard.app.async_session") as mock_factory,
            patch(
                "dashboard.app.get_wrapped_years",
                new_callable=AsyncMock,
                return_value=[2026, 2025],
            ),
            patch(
                "dashboard.app.get_all_members",
                new_callable=AsyncMock,
                return_value=[
                    {
                        "id": 123456789012345678,
                        "username": "alice",
                        "display_name": "Alice",
                        "avatar_url": None,
                        "departed": False,
                    }
                ],
            ),
        ):
            mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/wrapped")

        assert resp.status_code == 200
        assert "2026 Wrapped" in resp.text
        assert "Alice" in resp.text
        assert "123456789012345678" in resp.text

    @pytest.mark.asyncio
    async def test_server_wrapped_api_returns_json(self):
        mock_session = AsyncMock()
        fake_payload = {
            "scope": "server",
            "year": 2026,
            "overview": {"total_messages": 420},
        }
        with (
            patch("dashboard.app.async_session") as mock_factory,
            patch(
                "dashboard.app.get_server_wrapped",
                new_callable=AsyncMock,
                return_value=fake_payload,
            ) as mock_query,
        ):
            mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/api/wrapped/2026")

        assert resp.status_code == 200
        assert resp.json() == fake_payload
        mock_query.assert_awaited_once_with(mock_session, 2026)

    @pytest.mark.asyncio
    async def test_server_wrapped_api_rejects_out_of_range_year(self):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get("/api/wrapped/1999")
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_member_wrapped_api_returns_json(self):
        mock_session = AsyncMock()
        fake_payload = {
            "scope": "member",
            "year": 2026,
            "member": {"id": "42", "display_name": "Alice"},
        }
        with (
            patch("dashboard.app.async_session") as mock_factory,
            patch(
                "dashboard.app.get_member_wrapped",
                new_callable=AsyncMock,
                return_value=fake_payload,
            ) as mock_query,
        ):
            mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/api/wrapped/2026/member/42")

        assert resp.status_code == 200
        assert resp.json() == fake_payload
        mock_query.assert_awaited_once_with(mock_session, 42, 2026)

    @pytest.mark.asyncio
    async def test_member_wrapped_api_404_when_not_found(self):
        mock_session = AsyncMock()
        with (
            patch("dashboard.app.async_session") as mock_factory,
            patch(
                "dashboard.app.get_member_wrapped",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/api/wrapped/2026/member/999")

        assert resp.status_code == 404
