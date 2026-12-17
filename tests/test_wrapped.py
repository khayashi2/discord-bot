"""Tests for the 2026 Wrapped analytics engine and FastAPI endpoints."""

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from dashboard.app import app, templates
from dashboard.pdf_export import (
    IMAGE_END_ANCHOR,
    IMAGE_PADDING_PX,
    wrapped_member_avatar_urls,
    wrapped_member_png_context,
    wrapped_server_avatar_urls,
    wrapped_server_png_context,
)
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


def _sample_server_wrapped():
    return {
        "scope": "server",
        "year": 2026,
        "persona": {
            "title": "Certified Late-Night Yappers",
            "subtitle": "Sleep is optional.",
            "emoji": "🌙",
            "accent": "#a855f7",
        },
        "overview": {
            "total_messages": 1234,
            "prev_year_messages": 1000,
            "yoy_delta_pct": 23.4,
            "total_words": 9876,
            "total_chars": 50000,
            "active_members": 18,
            "active_channels": 6,
            "active_days": 300,
            "avg_messages_per_day": 4.1,
            "longest_streak_days": 21,
            "longest_streak_start": "2026-03-01",
            "longest_streak_end": "2026-03-21",
            "total_reactions": 450,
            "total_attachments": 88,
            "total_emoji": 320,
            "total_mentions": 70,
            "total_links": 42,
            "newcomers_count": 3,
            "newcomers": [],
            "departed_count": 1,
        },
        "rhythm": {
            "monthly_activity": [
                {"month": i + 1, "label": m, "count": (i + 1) * 10}
                for i, m in enumerate(
                    [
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
                    ]
                )
            ],
            "busiest_month": {"month": 12, "label": "Dec", "count": 120},
            "quietest_month": {"month": 1, "label": "Jan", "count": 10},
            "busiest_day": {
                "date": "2026-12-01",
                "label": "December 01, 2026",
                "count": 99,
                "top_channel": "general",
            },
            "hourly_activity": [],
            "peak_hour": {"hour": 22, "label": "10 PM", "count": 150},
            "peak_day_of_week": {"day": "Friday", "count": 260},
            "night_owl_pct": 18.5,
        },
        "channels": {
            "top_channels": [
                {
                    "id": "10",
                    "name": "general",
                    "type": "text",
                    "is_thread": False,
                    "count": 800,
                    "share_pct": 64.8,
                }
            ],
            "top_threads": [{"id": "11", "name": "trip-planning", "count": 45}],
            "quietest_channel": None,
        },
        "people": {
            "top_chatters": [
                {
                    "id": "100",
                    "display_name": "Alice",
                    "avatar_url": "https://cdn.discordapp.com/avatars/100/a.png",
                    "departed": False,
                    "count": 500,
                    "share_pct": 40.5,
                }
            ]
        },
        "language": {
            "top_words": [{"word": "vibes", "count": 44}],
            "top_emoji": [{"emoji": "🔥", "count": 30}],
            "top_reaction_emoji": [{"emoji": "<:kekw:12345>", "count": 55}],
            "top_catchphrases": [{"phrase": "skill issue", "total_uses": 12}],
            "brainrot_champion": {"display_name": "Bob", "count": 19},
            "profanity_champion": None,
        },
        "hall_of_fame": {
            "most_reacted_messages": [
                {
                    "id": "900",
                    "content": "legendary quote",
                    "author_name": "Alice",
                    "author_avatar": "https://cdn.discordapp.com/avatars/100/a.png",
                    "channel_name": "general",
                    "date": "Oct 10, 2026",
                    "reaction_count": 14,
                    "reactions": [{"emoji": "<:kekw:12345>", "count": 9}],
                }
            ],
            "funniest_member": {"display_name": "Alice", "count": 30},
            "longest_message": None,
            "top_domains": [{"domain": "youtube.com", "count": 18}],
        },
        "connections": {
            "soulmates_source": "replies",
            "chat_soulmates": [
                {
                    "member_a": {
                        "id": "100",
                        "display_name": "Alice",
                        "avatar_url": "https://cdn.discordapp.com/avatars/100/a.png",
                    },
                    "member_b": {
                        "id": "200",
                        "display_name": "Bob",
                        "avatar_url": None,
                    },
                    "count": 32,
                }
            ],
            "most_pinged": [{"display_name": "Bob", "count": 17}],
            "biggest_pinger": {"display_name": "Alice", "count": 21},
        },
        "awards": [
            {
                "title": "Night Owl",
                "icon": "🦉",
                "member_name": "Alice",
                "member_avatar": None,
                "detail": "120 messages between 12–4 AM",
            }
        ],
    }


def _sample_member_wrapped():
    return {
        "scope": "member",
        "year": 2026,
        "member": {
            "id": "100",
            "username": "alice",
            "display_name": "Alice",
            "avatar_url": "https://cdn.discordapp.com/avatars/100/a.png",
            "joined_at": "Jan 02, 2024",
            "departed": False,
        },
        "persona": {
            "title": "The Main Character",
            "subtitle": "The server ran on your keyboard.",
            "emoji": "👑",
            "accent": "#f59e0b",
            "badges": ["👑 #1 Chatter", "🔥 21-Day Streak"],
        },
        "overview": {
            "total_messages": 500,
            "prev_year_messages": 400,
            "yoy_delta_pct": 25.0,
            "rank": 1,
            "active_members_total": 18,
            "percentile": 5.6,
            "share_of_server_pct": 40.5,
            "total_words": 4200,
            "total_chars": 21000,
            "avg_message_length": 42.0,
            "active_days": 200,
            "longest_streak_days": 21,
            "attachments_shared": 30,
            "emoji_used": 120,
            "messages_edited": 12,
            "links_shared": 15,
            "first_message": {
                "date": "Jan 01, 12:05 AM",
                "channel_name": "general",
                "snippet": "happy new year!",
            },
        },
        "rhythm": {
            "monthly_activity": [
                {"month": i + 1, "label": m, "count": 40}
                for i, m in enumerate(
                    [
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
                    ]
                )
            ],
            "busiest_month": {"month": 5, "label": "May", "count": 75},
            "busiest_day": {
                "date": "2026-05-10",
                "label": "May 10, 2026",
                "count": 33,
            },
            "hourly_activity": [],
            "peak_hour": {"hour": 23, "label": "11 PM", "count": 65},
            "peak_day_of_week": {"day": "Saturday", "count": 90},
            "night_owl_pct": 22.0,
        },
        "channels": {
            "top_channels": [
                {
                    "id": "10",
                    "name": "general",
                    "is_thread": False,
                    "count": 350,
                    "share_pct": 70.0,
                }
            ],
            "channels_visited": 5,
        },
        "language": {
            "top_words": [{"word": "vibes", "count": 20}],
            "unique_words": 850,
            "vocab_ttr": 0.42,
            "top_emoji": [{"emoji": "<a:party:999>", "count": 15}],
            "top_catchphrases": [],
            "brainrot_hits": 11,
            "top_brainrot_terms": [{"term": "no cap", "count": 6}],
            "profanity_count": 3,
            "top_profanity_word": "damn",
            "top_domains": [{"domain": "youtube.com", "count": 9}],
        },
        "inner_circle": {
            "source": "replies",
            "soulmate": {
                "id": "200",
                "display_name": "Bob",
                "avatar_url": "https://cdn.discordapp.com/avatars/200/b.png",
                "count": 32,
            },
            "top_buddies": [],
            "most_pinged_by": [{"display_name": "Bob", "count": 9}],
            "most_pinged": [{"display_name": "Bob", "count": 11}],
        },
        "hall_of_fame": {
            "total_reactions_received": 140,
            "top_reactions_received": [{"emoji": "😂", "count": 40}],
            "most_reacted_message": {
                "id": "900",
                "content": "legendary quote",
                "channel_name": "general",
                "date": "Oct 10, 2026",
                "reaction_count": 14,
                "reactions": [{"emoji": "<:kekw:12345>", "count": 9}],
            },
            "longest_message": None,
        },
        "extras": {
            "year_status": {"status": "active", "note": "MVP all year"},
            "tier_placements": [{"list_name": "Funniest", "tier": "S"}],
        },
    }


class TestWrappedPngExport:
    def test_server_png_context_and_template_render(self):
        data = _sample_server_wrapped()
        urls = wrapped_server_avatar_urls(data)
        assert "https://cdn.discordapp.com/avatars/100/a.png" in urls

        avatar_url = "https://cdn.discordapp.com/avatars/100/a.png"
        ctx = wrapped_server_png_context(
            data,
            {avatar_url: "data:image/png;base64,AA"},
            date(2026, 12, 17),
        )
        assert ctx["top_emoji"][0]["emoji"] == ":kekw:"
        html = templates.env.get_template("pdf/wrapped_server.html").render(
            image=True,
            image_padding=IMAGE_PADDING_PX,
            image_end_anchor=IMAGE_END_ANCHOR,
            **ctx,
        )
        assert f'id="{IMAGE_END_ANCHOR}"' in html
        assert "Certified Late-Night Yappers" in html
        assert "legendary quote" in html
        assert "data:image/png;base64,AA" in html

    def test_member_png_context_and_template_render(self):
        data = _sample_member_wrapped()
        urls = wrapped_member_avatar_urls(data)
        assert set(urls) == {
            "https://cdn.discordapp.com/avatars/100/a.png",
            "https://cdn.discordapp.com/avatars/200/b.png",
        }

        ctx = wrapped_member_png_context(data, {}, date(2026, 12, 17))
        assert ctx["top_emoji"][0]["emoji"] == ":party:"
        html = templates.env.get_template("pdf/wrapped_member.html").render(
            image=True,
            image_padding=IMAGE_PADDING_PX,
            image_end_anchor=IMAGE_END_ANCHOR,
            **ctx,
        )
        assert f'id="{IMAGE_END_ANCHOR}"' in html
        assert "The Main Character" in html
        assert "MVP all year" in html
        assert "Funniest" in html

    @pytest.mark.asyncio
    async def test_export_server_wrapped_png_route(self):
        mock_session = AsyncMock()
        fake_png = b"\x89PNG\r\n\x1a\nfake-server"
        with (
            patch("dashboard.app.async_session") as mock_factory,
            patch(
                "dashboard.app.get_server_wrapped",
                new_callable=AsyncMock,
                return_value=_sample_server_wrapped(),
            ),
            patch(
                "dashboard.app.fetch_avatars",
                new_callable=AsyncMock,
                return_value={},
            ),
            patch("dashboard.app.export_date", return_value=date(2026, 12, 17)),
            patch("dashboard.app.render_png", return_value=fake_png),
        ):
            mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/wrapped/2026/export.png")

        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        assert (
            "Server Wrapped - 2026 - 2026-12-17.png"
            in resp.headers["content-disposition"]
        )
        assert resp.content == fake_png

    @pytest.mark.asyncio
    async def test_export_member_wrapped_png_route(self):
        mock_session = AsyncMock()
        fake_png = b"\x89PNG\r\n\x1a\nfake-member"
        with (
            patch("dashboard.app.async_session") as mock_factory,
            patch(
                "dashboard.app.get_member_wrapped",
                new_callable=AsyncMock,
                return_value=_sample_member_wrapped(),
            ),
            patch(
                "dashboard.app.fetch_avatars",
                new_callable=AsyncMock,
                return_value={},
            ),
            patch("dashboard.app.export_date", return_value=date(2026, 12, 17)),
            patch("dashboard.app.render_png", return_value=fake_png),
        ):
            mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get("/wrapped/2026/member/100/export.png")

        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        assert (
            "Wrapped - 2026 - Alice - 2026-12-17.png"
            in resp.headers["content-disposition"]
        )
        assert resp.content == fake_png

    @pytest.mark.asyncio
    async def test_export_member_wrapped_png_404_when_unknown(self):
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
                resp = await client.get("/wrapped/2026/member/999/export.png")

        assert resp.status_code == 404
