"""Tests for the dashboard FastAPI app and analytics queries."""

from contextlib import ExitStack
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from dashboard.app import app
from dashboard.queries import (
    EMOJI_PATTERN,
    FILTERED_WORDS,
    STOPWORDS,
    URL_PATTERN,
    WORD_PATTERN,
    _build_brainrot_pattern,
    _clean_content,
    _count_brainrot_in_message,
    _extract_ngrams,
    _is_filtered_word,
    build_sidebar_members,
    server_start_year,
)
from db.models import YEAR_STATUSES

# ---------------------------------------------------------------------------
# Utility function tests (no DB required)
# ---------------------------------------------------------------------------


def _count_emojis(text: str) -> int:
    """Count emoji in text using the shared pattern."""
    return len(EMOJI_PATTERN.findall(text))


def test_word_pattern_extracts_words():
    """WORD_PATTERN should match words with 3+ letters."""
    words = WORD_PATTERN.findall("Hi there, how are you doing today?")
    assert "there" in words
    assert "how" in words
    assert "are" in words
    # "Hi" is only 2 chars, should be excluded
    assert "Hi" not in words


def test_stopwords_filters_common_words():
    """Stopwords set should contain common English words."""
    assert "the" in STOPWORDS
    assert "and" in STOPWORDS
    assert "lol" in STOPWORDS


def test_emoji_pattern_matches_unicode():
    """Emoji pattern should detect Unicode emoji."""
    assert _count_emojis("Hello \U0001f60a") == 1
    assert _count_emojis("No emoji here") == 0


def test_emoji_pattern_matches_custom_discord():
    """Emoji pattern should detect custom Discord emoji."""
    assert _count_emojis("Nice <:pepe:123456789>") == 1
    assert _count_emojis("<a:animated:99999>") == 1


def test_url_pattern_strips_urls():
    """URL_PATTERN should match http/https and www URLs."""
    text = "check https://example.com and www.foo.org here"
    cleaned = URL_PATTERN.sub("", text)
    assert "https://example.com" not in cleaned
    assert "www.foo.org" not in cleaned
    assert "check" in cleaned


def test_clean_content_removes_urls():
    """_clean_content should strip URLs from text."""
    result = _clean_content("visit https://discord.gg/abc for info")
    assert "https://discord.gg/abc" not in result
    assert "visit" in result


def test_is_filtered_word_excludes_extensions_and_stopwords():
    """_is_filtered_word should catch stopwords, extensions, and domains."""
    assert _is_filtered_word("jpg") is True
    assert _is_filtered_word("com") is True
    assert _is_filtered_word("https") is True
    assert _is_filtered_word("the") is True
    assert _is_filtered_word("discord") is False
    assert _is_filtered_word("hello") is False


def test_filtered_words_contains_expected():
    """FILTERED_WORDS should include file extensions and domain suffixes."""
    assert "gif" in FILTERED_WORDS
    assert "pdf" in FILTERED_WORDS
    assert "org" in FILTERED_WORDS


def test_extract_ngrams_produces_phrases():
    """_extract_ngrams should produce 2-4 word phrases from text."""
    ngrams = _extract_ngrams("skill issue detected right now")
    assert "skill issue" in ngrams
    assert "issue detected" in ngrams
    assert "skill issue detected" in ngrams


def test_extract_ngrams_filters_stopword_heavy():
    """N-grams where >50% of words are stopwords should be excluded."""
    ngrams = _extract_ngrams("the and but not")
    # All words are stopwords, so all n-grams are >50% stopwords
    assert len(ngrams) == 0


def test_extract_ngrams_keeps_partial_stopword_phrases():
    """N-grams with some stopwords (<=50%) should be kept."""
    ngrams = _extract_ngrams("out of pocket behavior")
    # "of" is 2 chars → excluded by WORD_PATTERN, so words are [out, pocket, behavior].
    # "out" is a stopword (1/2 = 0.5), which is NOT > 0.5, so the 2-gram passes.
    assert "out pocket" in ngrams
    assert "pocket behavior" in ngrams


def test_extract_ngrams_filters_domain_words():
    """FILTERED_WORDS should be excluded before n-gram generation."""
    ngrams = _extract_ngrams("check this jpg file")
    # "jpg" should be filtered out, so "this jpg" should not appear
    assert all("jpg" not in ng for ng in ngrams)


# ---------------------------------------------------------------------------
# Endpoint tests (mock DB queries)
# ---------------------------------------------------------------------------

MOCK_QUERY_RESULTS = {
    "get_overview": {
        "total_messages": 1234,
        "total_members": 56,
        "total_channels": 8,
        "messages_today": 42,
    },
    "get_top_users": [
        {
            "username": "alice",
            "display_name": "Alice",
            "avatar_url": None,
            "count": 500,
        },
    ],
    "get_activity_over_time": [{"day": "2026-04-01", "count": 100}],
    "get_top_words": [{"word": "discord", "count": 50}],
    "get_emoji_stats": {
        "total_emoji": 200,
        "msgs_with_emoji": 80,
        "top_emoji": [{"emoji": "\U0001f60a", "count": 30}],
    },
    "get_profanity_leaderboard": [
        {"display_name": "Bob", "avatar_url": None, "count": 42},
    ],
    "get_activity_heatmap": [{"dow": 1, "hour": 14, "count": 25}],
    "get_awards": [
        {
            "title": "Chatterbox",
            "icon": "\U0001f4ac",
            "member_display_name": "Alice",
            "member_avatar_url": None,
            "detail_text": "500 messages sent",
        },
    ],
    "get_vocabulary_diversity": [
        {
            "display_name": "Alice",
            "ttr": 0.45,
            "unique_words": 450,
            "total_words": 1000,
        },
    ],
    "get_conversation_flow": [
        {"from_user": "Alice", "to_user": "Bob", "count": 30},
    ],
    "get_peak_hours": [{"hour": 14, "count": 50}],
    "get_reaction_time_kings": [
        {"display_name": "Alice", "avg_seconds": 32.5, "response_count": 15},
    ],
    "get_channel_activity": [
        {"name": "general", "count": 1000, "last_message": "2026-04-03 14:30"},
    ],
    "get_digest": {
        "today_msgs": 42,
        "yesterday_msgs": 38,
        "msg_delta_pct": 10.5,
        "today_users": 5,
        "yesterday_users": 4,
        "user_delta_pct": 25.0,
        "week_msgs": 300,
        "last_week_msgs": 280,
        "week_msg_delta_pct": 7.1,
        "week_users": 12,
        "last_week_users": 10,
        "week_user_delta_pct": 20.0,
    },
    "get_unique_users_over_time": [{"day": "2026-04-01", "unique_users": 8}],
    "get_word_cloud_data": [{"word": "discord", "count": 50}],
    "get_sentiment_trend": [{"day": "2026-04-01", "positive": 10, "negative": 3}],
    "get_catchphrase_lifespans": {
        "phrases": [
            {
                "phrase": "skill issue",
                "total_uses": 25,
                "unique_users": 4,
                "first_seen": "2026-03-01",
                "last_seen": "2026-04-03",
                "peak_week": "2026-03-16",
                "peak_count": 8,
                "status": "peaked",
            },
        ],
        "timelines": {
            "skill issue": [
                {"week": "2026-03-01", "count": 3},
                {"week": "2026-03-08", "count": 8},
            ],
        },
    },
    "get_brainrot_leaderboard": [
        {
            "display_name": "Alice",
            "avatar_url": None,
            "keyword_count": 30,
            "repeated_msg_count": 5,
            "total_score": 35,
        },
    ],
    "get_top_brainrot_terms": [
        {"term": "skibidi", "count": 15},
        {"term": "rizz", "count": 12},
    ],
    "get_brainrot_trend": [{"day": "2026-04-01", "count": 8}],
}


def _patch_queries(stack: ExitStack, results: dict) -> None:
    """Patch all dashboard query functions using an ExitStack for safe cleanup."""
    base = "dashboard.app"
    for name, value in results.items():
        stack.enter_context(patch(f"{base}.{name}", AsyncMock(return_value=value)))


def _patch_session(stack: ExitStack) -> None:
    """Patch the async_session factory with a mock."""
    mock_session_factory = stack.enter_context(patch("dashboard.app.async_session"))
    mock_session = AsyncMock()
    mock_session_factory.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session_factory.return_value.__aexit__ = AsyncMock(return_value=False)


@pytest.mark.asyncio
async def test_health_endpoint():
    """Health endpoint should return ok status."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_index_returns_html_with_data():
    """Index page should return HTML with analytics data when queries succeed."""
    with ExitStack() as stack:
        _patch_session(stack)
        _patch_queries(stack, MOCK_QUERY_RESULTS)
        stack.enter_context(
            patch(
                "dashboard.app.settings.load_profanity_words", return_value=frozenset()
            )
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/")

        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]

        html = response.text
        # Check overview stats appear
        assert "1234" in html  # total_messages
        assert "42" in html  # messages_today

        # Check chart canvases are present
        assert 'id="activityChart"' in html
        assert 'id="topUsersChart"' in html

        # Check data is injected as JSON for Chart.js
        assert "discord" in html  # top word
        assert "Alice" in html  # top user


@pytest.mark.asyncio
async def test_index_handles_empty_data():
    """Index page should render gracefully with no data."""
    empty_results = {
        "get_overview": {
            "total_messages": 0,
            "total_members": 0,
            "total_channels": 0,
            "messages_today": 0,
        },
        "get_top_users": [],
        "get_activity_over_time": [],
        "get_top_words": [],
        "get_emoji_stats": {"total_emoji": 0, "msgs_with_emoji": 0, "top_emoji": []},
        "get_profanity_leaderboard": [],
        "get_activity_heatmap": [],
        "get_awards": [],
        "get_vocabulary_diversity": [],
        "get_conversation_flow": [],
        "get_peak_hours": [],
        "get_reaction_time_kings": [],
        "get_channel_activity": [],
        "get_digest": {
            "today_msgs": 0,
            "yesterday_msgs": 0,
            "msg_delta_pct": 0,
            "today_users": 0,
            "yesterday_users": 0,
            "user_delta_pct": 0,
            "week_msgs": 0,
            "last_week_msgs": 0,
            "week_msg_delta_pct": 0,
            "week_users": 0,
            "last_week_users": 0,
            "week_user_delta_pct": 0,
        },
        "get_unique_users_over_time": [],
        "get_word_cloud_data": [],
        "get_sentiment_trend": [],
        "get_catchphrase_lifespans": {"phrases": [], "timelines": {}},
        "get_brainrot_leaderboard": [],
        "get_top_brainrot_terms": [],
        "get_brainrot_trend": [],
    }

    with ExitStack() as stack:
        _patch_session(stack)
        _patch_queries(stack, empty_results)
        stack.enter_context(
            patch(
                "dashboard.app.settings.load_profanity_words", return_value=frozenset()
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.settings.load_brainrot_words", return_value=frozenset()
            )
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/")

        assert response.status_code == 200
        assert "No activity data yet" in response.text
        assert "No user data yet" in response.text


@pytest.mark.asyncio
async def test_user_page_returns_html():
    """User stats page should return HTML with member dropdown."""
    with ExitStack() as stack:
        _patch_session(stack)
        stack.enter_context(
            patch(
                "dashboard.app.get_all_members",
                AsyncMock(
                    return_value=[
                        {
                            "id": 1,
                            "username": "alice",
                            "display_name": "Alice",
                            "avatar_url": None,
                        },
                    ]
                ),
            )
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/user")

        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        assert "Alice" in response.text
        assert "user-select" in response.text


@pytest.mark.asyncio
async def test_user_page_tags_departed_members():
    """Departed members appear in the dropdown tagged "(Left)"."""
    members = [
        {
            "id": 1,
            "username": "alice",
            "display_name": "Alice",
            "avatar_url": None,
            "departed": False,
        },
        {
            "id": 2,
            "username": "bob",
            "display_name": "Bob",
            "avatar_url": None,
            "departed": True,
        },
    ]
    with ExitStack() as stack:
        _patch_session(stack)
        stack.enter_context(
            patch("dashboard.app.get_all_members", AsyncMock(return_value=members))
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/user")

        assert response.status_code == 200
        assert "Bob (Left)" in response.text
        assert "Alice (Left)" not in response.text


@pytest.mark.asyncio
async def test_user_stats_api_returns_json():
    """User stats API should return JSON with analytics for an existing member."""
    with ExitStack() as stack:
        mock_session_factory = stack.enter_context(patch("dashboard.app.async_session"))
        mock_session = AsyncMock()
        # Return 1 for the member-existence check (session.scalar)
        mock_session.scalar = AsyncMock(return_value=1)
        mock_session_factory.return_value.__aenter__ = AsyncMock(
            return_value=mock_session
        )
        mock_session_factory.return_value.__aexit__ = AsyncMock(return_value=False)

        stack.enter_context(
            patch(
                "dashboard.app.get_user_top_words",
                AsyncMock(return_value=[{"word": "hello", "count": 10}]),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_message_count",
                AsyncMock(return_value=100),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_activity_over_time",
                AsyncMock(return_value=[{"day": "2026-04-01", "count": 10}]),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_emoji_stats",
                AsyncMock(
                    return_value={
                        "total_emoji": 30,
                        "msgs_with_emoji": 15,
                        "top_emoji": [{"emoji": "\U0001f60a", "count": 10}],
                    }
                ),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_top_profanity_words",
                AsyncMock(return_value=[{"word": "damn", "count": 5}]),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_peak_hours",
                AsyncMock(
                    return_value=[{"hour": 14, "count": 20}],
                ),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_vocabulary_diversity",
                AsyncMock(
                    return_value={
                        "ttr": 0.456,
                        "unique_words": 200,
                        "total_words": 438,
                    },
                ),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_catchphrase_lifespans",
                AsyncMock(return_value={"phrases": [], "timelines": {}}),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_brainrot_stats",
                AsyncMock(
                    return_value={
                        "top_terms": [{"term": "rizz", "count": 3}],
                        "repeated_msg_count": 1,
                        "total_keyword_hits": 10,
                    }
                ),
            )
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/user/12345")

        assert response.status_code == 200
        data = response.json()
        assert data["message_count"] == 100
        assert data["top_words"][0]["word"] == "hello"
        assert data["activity"][0]["day"] == "2026-04-01"
        assert data["emoji_stats"]["total_emoji"] == 30
        assert data["profanity_words"][0]["word"] == "damn"
        assert data["peak_hours"][0]["hour"] == 14
        assert data["vocabulary"]["ttr"] == 0.456
        assert data["brainrot_stats"]["top_terms"][0]["term"] == "rizz"
        assert data["brainrot_stats"]["total_keyword_hits"] == 10


@pytest.mark.asyncio
async def test_user_stats_api_with_range_parameter():
    """User stats API should pass cutoff to query functions when range is provided."""
    with ExitStack() as stack:
        mock_session_factory = stack.enter_context(patch("dashboard.app.async_session"))
        mock_session = AsyncMock()
        mock_session.scalar = AsyncMock(return_value=1)
        mock_session_factory.return_value.__aenter__ = AsyncMock(
            return_value=mock_session
        )
        mock_session_factory.return_value.__aexit__ = AsyncMock(return_value=False)

        mock_top_words = stack.enter_context(
            patch(
                "dashboard.app.get_user_top_words",
                AsyncMock(return_value=[]),
            )
        )
        stack.enter_context(
            patch("dashboard.app.get_user_message_count", AsyncMock(return_value=0))
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_activity_over_time",
                AsyncMock(return_value=[]),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_emoji_stats",
                AsyncMock(
                    return_value={
                        "total_emoji": 0,
                        "msgs_with_emoji": 0,
                        "top_emoji": [],
                    }
                ),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_top_profanity_words",
                AsyncMock(return_value=[]),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_peak_hours",
                AsyncMock(return_value=[]),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_vocabulary_diversity",
                AsyncMock(return_value={"ttr": 0, "unique_words": 0, "total_words": 0}),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_catchphrase_lifespans",
                AsyncMock(return_value={"phrases": [], "timelines": {}}),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_brainrot_stats",
                AsyncMock(
                    return_value={
                        "top_terms": [],
                        "repeated_msg_count": 0,
                        "total_keyword_hits": 0,
                    }
                ),
            )
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/user/12345?range=7d")

        assert response.status_code == 200
        # Verify that after was passed (non-None) to query functions
        call_kwargs = mock_top_words.call_args
        assert call_kwargs.kwargs["after"] is not None


@pytest.mark.asyncio
async def test_user_stats_api_ignores_invalid_range():
    """User stats API should treat invalid range as all-time (after=None)."""
    with ExitStack() as stack:
        mock_session_factory = stack.enter_context(patch("dashboard.app.async_session"))
        mock_session = AsyncMock()
        mock_session.scalar = AsyncMock(return_value=1)
        mock_session_factory.return_value.__aenter__ = AsyncMock(
            return_value=mock_session
        )
        mock_session_factory.return_value.__aexit__ = AsyncMock(return_value=False)

        mock_top_words = stack.enter_context(
            patch(
                "dashboard.app.get_user_top_words",
                AsyncMock(return_value=[]),
            )
        )
        stack.enter_context(
            patch("dashboard.app.get_user_message_count", AsyncMock(return_value=0))
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_activity_over_time",
                AsyncMock(return_value=[]),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_emoji_stats",
                AsyncMock(
                    return_value={
                        "total_emoji": 0,
                        "msgs_with_emoji": 0,
                        "top_emoji": [],
                    }
                ),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_top_profanity_words",
                AsyncMock(return_value=[]),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_peak_hours",
                AsyncMock(return_value=[]),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_vocabulary_diversity",
                AsyncMock(return_value={"ttr": 0, "unique_words": 0, "total_words": 0}),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_catchphrase_lifespans",
                AsyncMock(return_value={"phrases": [], "timelines": {}}),
            )
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_user_brainrot_stats",
                AsyncMock(
                    return_value={
                        "top_terms": [],
                        "repeated_msg_count": 0,
                        "total_keyword_hits": 0,
                    }
                ),
            )
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/user/12345?range=invalid")

        assert response.status_code == 200
        # Invalid range should result in after=None (all-time)
        call_kwargs = mock_top_words.call_args
        assert call_kwargs.kwargs["after"] is None


@pytest.mark.asyncio
async def test_user_stats_api_returns_404_for_unknown_member():
    """User stats API should return 404 for a non-existent member."""
    with ExitStack() as stack:
        mock_session_factory = stack.enter_context(patch("dashboard.app.async_session"))
        mock_session = AsyncMock()
        # Return 0 for the member-existence check
        mock_session.scalar = AsyncMock(return_value=0)
        mock_session_factory.return_value.__aenter__ = AsyncMock(
            return_value=mock_session
        )
        mock_session_factory.return_value.__aexit__ = AsyncMock(return_value=False)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/user/999999")

        assert response.status_code == 404
        assert response.json()["detail"] == "Member not found"


# ---------------------------------------------------------------------------
# Brainrot matching helper tests (no DB required)
# ---------------------------------------------------------------------------


def test_build_brainrot_pattern_matches_short_words():
    """Brainrot pattern should match short terms like 'fr' with word boundaries."""
    pattern = _build_brainrot_pattern(frozenset({"fr", "sus", "mid"}))
    assert pattern is not None
    assert pattern.search("thats fr so true")
    assert not pattern.search("from here")


def test_build_brainrot_pattern_case_insensitive():
    """Brainrot pattern should match regardless of case."""
    pattern = _build_brainrot_pattern(frozenset({"sus", "rizz"}))
    assert pattern is not None
    assert pattern.search("That's SUS")
    assert pattern.search("rizz")
    assert pattern.search("RIZZ")


def test_build_brainrot_pattern_returns_none_for_empty():
    """Empty word set should produce None pattern."""
    assert _build_brainrot_pattern(frozenset()) is None


def test_count_brainrot_single_words():
    """Should count single brainrot words in a message."""
    pattern = _build_brainrot_pattern(frozenset({"sus", "mid", "rizz"}))
    total, terms = _count_brainrot_in_message("thats sus and mid", pattern, [])
    assert terms["sus"] == 1
    assert terms["mid"] == 1
    assert total == 2


def test_count_brainrot_multi_word_phrases():
    """Should detect multi-word brainrot phrases."""
    pattern = _build_brainrot_pattern(frozenset({"sus"}))
    total, terms = _count_brainrot_in_message(
        "thats no cap so true", pattern, ["no cap"]
    )
    assert terms["no cap"] == 1
    assert total >= 1


def test_count_brainrot_no_false_positives_inside_words():
    """Short brainrot terms should not match inside longer words."""
    pattern = _build_brainrot_pattern(frozenset({"fr", "cap"}))
    total, terms = _count_brainrot_in_message("from the captain", pattern, [])
    assert total == 0


def test_count_brainrot_multi_phrase_boundary_check():
    """Multi-word phrases should respect word boundaries."""
    total, terms = _count_brainrot_in_message("no capital letters", None, ["no cap"])
    assert terms.get("no cap", 0) == 0


def test_count_brainrot_no_double_counting():
    """Single-word 'cap' should not be counted when 'no cap' already matched."""
    pattern = _build_brainrot_pattern(frozenset({"cap", "sus"}))
    total, terms = _count_brainrot_in_message(
        "thats no cap bro sus", pattern, ["no cap"]
    )
    assert terms["no cap"] == 1
    assert terms.get("cap", 0) == 0  # cap is inside "no cap" span
    assert terms["sus"] == 1
    assert total == 2


# ---------------------------------------------------------------------------
# Config brainrot loading tests
# ---------------------------------------------------------------------------


def test_settings_loads_brainrot_words():
    """Settings should load brainrot words from the config file."""
    from config import Settings

    s = Settings()
    words = s.load_brainrot_words()
    assert isinstance(words, frozenset)
    assert "skibidi" in words
    assert "rizz" in words


def test_settings_caches_brainrot_words():
    """Subsequent calls should return the same cached frozenset."""
    from config import Settings

    s = Settings()
    first = s.load_brainrot_words()
    second = s.load_brainrot_words()
    assert first is second


def test_settings_brainrot_includes_multi_word():
    """Brainrot word list should include multi-word phrases."""
    from config import Settings

    s = Settings()
    words = s.load_brainrot_words()
    assert "no cap" in words
    assert "vibe check" in words


# ---------------------------------------------------------------------------
# Member Timeline
# ---------------------------------------------------------------------------


def test_server_start_year_from_snowflake():
    """A real Discord snowflake maps to its creation year."""
    assert server_start_year(175928847299117063, []) == 2016


def test_server_start_year_uses_earliest_fallback():
    """Without a guild ID the earliest known date wins; None values are skipped."""
    early = datetime(2019, 5, 1, tzinfo=UTC)
    late = datetime(2022, 1, 1, tzinfo=UTC)
    assert server_start_year(0, [late, None, early]) == 2019


def test_server_start_year_defaults_to_current_year():
    """With no guild ID and no dates, fall back to the current UTC year."""
    assert server_start_year(0, [None, None]) == datetime.now(UTC).year


def _session_patch(stack, scalar_value=1):
    """Patch async_session so `session.scalar` returns scalar_value."""
    factory = stack.enter_context(patch("dashboard.app.async_session"))
    session = AsyncMock()
    session.scalar = AsyncMock(return_value=scalar_value)
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    return session


@pytest.mark.asyncio
async def test_members_page_renders_with_data():
    """GET /members renders the page and embeds the timeline data."""
    timeline = {
        "years": [2023, 2024],
        "members": [],
        "statuses": [],
        "message_counts": {},
    }
    with ExitStack() as stack:
        _session_patch(stack)
        stack.enter_context(
            patch("dashboard.app.get_member_timeline", AsyncMock(return_value=timeline))
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/members")
    assert response.status_code == 200
    assert "Member Timeline" in response.text
    assert "data-timeline=" in response.text
    assert "2023" in response.text
    assert 'id="export-btn"' in response.text
    assert 'data-format="pdf"' in response.text
    assert 'data-format="png"' in response.text
    # Data loaded, so the Export button is enabled.
    assert 'aria-controls="export-options" disabled' not in response.text
    assert 'aria-controls="export-options">' in response.text


@pytest.mark.asyncio
async def test_members_page_renders_when_query_fails():
    """GET /members still renders when the timeline query raises."""
    with ExitStack() as stack:
        _session_patch(stack)
        stack.enter_context(
            patch("dashboard.app.get_member_timeline", AsyncMock(side_effect=Exception))
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/members")
    assert response.status_code == 200
    assert "Member Timeline" in response.text
    assert "Couldn’t load Member Timeline data" in response.text
    # Nothing to export when the data didn't load.
    assert 'id="export-btn"' in response.text
    assert 'aria-controls="export-options" disabled>' in response.text


@pytest.mark.asyncio
async def test_members_page_has_no_error_banner_on_success():
    """The load-error banner only appears when the query fails."""
    timeline = {"years": [2024], "members": [], "statuses": [], "message_counts": {}}
    with ExitStack() as stack:
        _session_patch(stack)
        stack.enter_context(
            patch("dashboard.app.get_member_timeline", AsyncMock(return_value=timeline))
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/members")
    assert "Couldn’t load Member Timeline data" not in response.text


def _member_row(member_id, name, joined=None, departed=None):
    """A stand-in for a Member row from get_member_timeline's select."""
    return SimpleNamespace(
        id=member_id,
        username=name,
        display_name=None,
        avatar_url=None,
        joined_at=joined,
        departed_at=departed,
    )


def test_build_sidebar_members_groups_and_sorts():
    """Members group by Join Date year, else first-seen year, else Unknown."""
    rows = [
        _member_row(1, "zed", joined=datetime(2022, 5, 1, tzinfo=UTC)),
        _member_row(2, "amy"),  # posted but no Join Date
        _member_row(3, "bob"),  # never posted, no Join Date
        _member_row(
            4,
            "cal",
            joined=datetime(2021, 1, 1, tzinfo=UTC),
            departed=datetime(2023, 1, 1, tzinfo=UTC),
        ),
    ]
    first_seen = {2: datetime(2022, 1, 1, tzinfo=UTC)}
    members = build_sidebar_members(rows, first_seen)

    assert [m["id"] for m in members] == ["4", "2", "1", "3"]
    by_id = {m["id"]: m for m in members}
    assert by_id["2"]["group_year"] == 2022
    assert by_id["2"]["first_seen"] == "2022-01-01T00:00:00+00:00"
    assert by_id["3"]["group_year"] is None
    assert by_id["3"]["lurker"] is True
    assert by_id["4"]["departed"] is True
    assert by_id["4"]["lurker"] is False
    assert by_id["1"]["display_name"] == "zed"


async def _put(path, json, scalar_value=1):
    """PUT to the API with a mocked session and operations; return (resp, mock)."""
    with ExitStack() as stack:
        _session_patch(stack, scalar_value)
        stack.enter_context(
            patch("dashboard.app.get_timeline_start_year", AsyncMock(return_value=2020))
        )
        mock_set = stack.enter_context(
            patch("dashboard.app.set_year_status", AsyncMock())
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.put(path, json=json)
    return response, mock_set


@pytest.mark.asyncio
async def test_put_year_status_valid():
    """A valid PUT stores the status and returns the member ID as a string."""
    big_id = 175928847299117063
    year = datetime.now(UTC).year
    response, mock_set = await _put(
        f"/api/members/{big_id}/years/{year}",
        {"status": YEAR_STATUSES[0], "note": "  hi  "},
    )
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "member_id": str(big_id),
        "year": year,
        "status": "active",
        "note": "hi",
    }
    mock_set.assert_awaited_once()
    assert mock_set.await_args.args[1:] == (big_id, year, "active", "hi")


@pytest.mark.asyncio
async def test_put_year_status_blank_note_becomes_none():
    """An empty note is stored as None."""
    response, _ = await _put(
        "/api/members/5/years/2024", {"status": "inactive", "note": "   "}
    )
    assert response.status_code == 200
    assert response.json()["note"] is None


@pytest.mark.asyncio
async def test_put_year_status_invalid_status():
    """An unknown status is rejected with 422."""
    response, mock_set = await _put("/api/members/5/years/2024", {"status": "bogus"})
    assert response.status_code == 422
    mock_set.assert_not_awaited()


@pytest.mark.asyncio
async def test_put_year_status_note_too_long():
    """A note over 200 characters is rejected with 422."""
    response, _ = await _put(
        "/api/members/5/years/2024", {"status": "active", "note": "x" * 201}
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_put_year_status_year_out_of_range():
    """Years before the start year or after the current year are rejected."""
    before, _ = await _put("/api/members/5/years/2019", {"status": "active"})
    after, _ = await _put(
        f"/api/members/5/years/{datetime.now(UTC).year + 1}", {"status": "active"}
    )
    assert before.status_code == 422
    assert after.status_code == 422


@pytest.mark.asyncio
async def test_put_year_status_unknown_member():
    """An unknown (or bot) member returns 404."""
    response, mock_set = await _put(
        "/api/members/5/years/2024", {"status": "active"}, scalar_value=0
    )
    assert response.status_code == 404
    mock_set.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_year_status_returns_204():
    """DELETE clears the status and returns 204."""
    with ExitStack() as stack:
        _session_patch(stack)
        mock_clear = stack.enter_context(
            patch("dashboard.app.clear_year_status", AsyncMock())
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.delete("/api/members/5/years/2024")
    assert response.status_code == 204
    mock_clear.assert_awaited_once()


@pytest.mark.asyncio
async def test_put_year_status_member_id_out_of_bigint_range():
    """A member ID past the BIGINT limit is a 422, not a database error."""
    response, mock_set = await _put(
        f"/api/members/{2**63}/years/2024", {"status": "active"}
    )
    assert response.status_code == 422
    mock_set.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_year_status_rejects_out_of_range_values():
    """DELETE bounds the member ID and year before touching the database."""
    with ExitStack() as stack:
        _session_patch(stack)
        mock_clear = stack.enter_context(
            patch("dashboard.app.clear_year_status", AsyncMock())
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            huge_year = await client.delete("/api/members/5/years/99999999999")
            huge_id = await client.delete(f"/api/members/{2**63}/years/2024")
    assert huge_year.status_code == 422
    assert huge_id.status_code == 422
    mock_clear.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_year_status_unknown_member():
    """DELETE for a member that does not exist returns 404."""
    with ExitStack() as stack:
        _session_patch(stack, scalar_value=0)
        stack.enter_context(patch("dashboard.app.clear_year_status", AsyncMock()))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.delete("/api/members/5/years/2024")
    assert response.status_code == 404
