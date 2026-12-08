"""Tests for the Tier List: models, operations and dashboard endpoints."""

from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from dashboard.app import app
from db.models import TIERS, TierList, TierPlacement
from db.operations import count_rankable_members, replace_tier_placements

BIG_ID = "175928847299117063"  # a real-size snowflake, past JS's safe integers


# ---- Models -----------------------------------------------------------------


def test_tiers_are_s_to_f_best_first():
    """TIERS is the fixed S-F order the page renders."""
    assert TIERS == ("S", "A", "B", "C", "D", "E", "F")


def test_tier_placement_key_and_constraint():
    """A Member is in at most one Tier per list; tiers are constrained to TIERS."""
    table = TierPlacement.__table__
    assert [c.name for c in table.primary_key.columns] == ["tier_list_id", "member_id"]
    (check,) = [c for c in table.constraints if c.name == "ck_tier_placements_tier"]
    assert str(check.sqltext) == "tier IN ('S','A','B','C','D','E','F')"


def test_tier_list_names_unique_ignoring_case():
    """The unique index is on lower(name), so "Funniest" and "funniest" clash."""
    (index,) = TierList.__table__.indexes
    assert index.unique
    assert "lower(tier_lists.name)" in str(
        index.expressions[0].compile(dialect=postgresql.dialect())
    )


# ---- Operations -------------------------------------------------------------


@pytest.mark.asyncio
async def test_count_rankable_members_uses_one_array_parameter():
    """IDs go in one ARRAY bind (= ANY), not an expanding IN list, and bots are
    excluded."""
    session = AsyncMock()
    session.scalar = AsyncMock(return_value=2)
    assert await count_rankable_members(session, [1, 2]) == 2
    stmt = session.scalar.await_args.args[0]
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "= ANY (%(member_ids)s::BIGINT[])" in sql
    assert "is_bot IS false" in sql


@pytest.mark.asyncio
async def test_replace_tier_placements_numbers_positions_per_tier():
    """Positions restart at 0 in each Tier, following list order."""
    session = AsyncMock()
    await replace_tier_placements(session, 7, {"S": [30, 10], "B": [], "F": [20]})
    assert session.execute.await_count == 2  # delete, then one insert
    insert = session.execute.await_args_list[1].args[0]
    rows = _rows_from_insert(insert)
    assert rows == [("F", 0, 20), ("S", 0, 30), ("S", 1, 10)]


def _rows_from_insert(insert):
    """Read (tier, position, member_id) rows back out of a multi-row insert."""
    params = insert.compile(dialect=postgresql.dialect()).params
    count = len([k for k in params if k.startswith("member_id")])
    return sorted(
        (params[f"tier_m{i}"], params[f"position_m{i}"], params[f"member_id_m{i}"])
        for i in range(count)
    )


@pytest.mark.asyncio
async def test_replace_tier_placements_empty_only_deletes():
    """An empty board deletes the list's placements and inserts nothing."""
    session = AsyncMock()
    await replace_tier_placements(session, 7, {tier: [] for tier in TIERS})
    assert session.execute.await_count == 1


# ---- Endpoints --------------------------------------------------------------


def _session(stack, first=(1,), scalar=None):
    """Patch async_session; `execute().first()` returns `first`."""
    factory = stack.enter_context(patch("dashboard.app.async_session"))
    session = AsyncMock()
    result = MagicMock()
    result.first.return_value = first
    session.execute = AsyncMock(return_value=result)
    session.scalar = AsyncMock(return_value=scalar)
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    return session


async def _call(method, path, json=None):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, json=json)


@pytest.mark.asyncio
async def test_tier_list_page_renders():
    """GET /tier-list embeds the members, lists and tiers."""
    with ExitStack() as stack:
        _session(stack)
        stack.enter_context(
            patch("dashboard.app.get_sidebar_members", AsyncMock(return_value=[]))
        )
        stack.enter_context(
            patch(
                "dashboard.app.get_tier_lists",
                AsyncMock(return_value=[{"id": 1, "name": "Funniest"}]),
            )
        )
        response = await _call("GET", "/tier-list")
    assert response.status_code == 200
    assert "data-tiers=" in response.text
    assert "Funniest" in response.text
    assert "Couldn’t load Tier List data" not in response.text
    assert 'id="export-btn"' in response.text
    # The Tier List page starts with Export disabled; JS enables it.
    assert 'aria-controls="export-options" disabled>' in response.text
    assert 'data-format="pdf"' in response.text
    assert 'data-format="png"' in response.text


@pytest.mark.asyncio
async def test_tier_list_page_shows_error_banner_when_query_fails():
    """The page still renders, with a banner, when loading fails."""
    with ExitStack() as stack:
        _session(stack)
        stack.enter_context(
            patch("dashboard.app.get_sidebar_members", AsyncMock(side_effect=Exception))
        )
        response = await _call("GET", "/tier-list")
    assert response.status_code == 200
    assert "Couldn’t load Tier List data" in response.text


@pytest.mark.asyncio
async def test_create_tier_list_strips_name():
    """POST creates a list (201) with a stripped name."""
    with ExitStack() as stack:
        _session(stack)
        create = stack.enter_context(
            patch("dashboard.app.create_tier_list", AsyncMock(return_value=5))
        )
        response = await _call("POST", "/api/tier-lists", {"name": "  Funniest  "})
    assert response.status_code == 201
    assert response.json() == {"id": 5, "name": "Funniest"}
    assert create.await_args.args[1] == "Funniest"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["", "   ", "x" * 81])
async def test_create_tier_list_rejects_bad_names(name):
    """Blank or over-long names are a 422."""
    with ExitStack() as stack:
        _session(stack)
        create = stack.enter_context(
            patch("dashboard.app.create_tier_list", AsyncMock())
        )
        response = await _call("POST", "/api/tier-lists", {"name": name})
    assert response.status_code == 422
    create.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "operation"),
    [
        ("POST", "/api/tier-lists", "create_tier_list"),
        ("PATCH", "/api/tier-lists/3", "rename_tier_list"),
    ],
)
async def test_taken_name_is_409(method, path, operation):
    """A name clash (unique index) is a 409, not a 500."""
    clash = IntegrityError("INSERT", {}, Exception("duplicate key"))
    with ExitStack() as stack:
        _session(stack)
        stack.enter_context(
            patch(f"dashboard.app.{operation}", AsyncMock(side_effect=clash))
        )
        response = await _call(method, path, {"name": "Funniest"})
    assert response.status_code == 409
    assert "already exists" in response.json()["detail"]


@pytest.mark.asyncio
async def test_rename_missing_list_is_404():
    with ExitStack() as stack:
        _session(stack)
        stack.enter_context(
            patch("dashboard.app.rename_tier_list", AsyncMock(return_value=False))
        )
        response = await _call("PATCH", "/api/tier-lists/3", {"name": "New name"})
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_get_missing_tier_list_is_404():
    with ExitStack() as stack:
        _session(stack)
        stack.enter_context(
            patch("dashboard.app.get_tier_list", AsyncMock(return_value=None))
        )
        response = await _call("GET", "/api/tier-lists/3")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_list_id_out_of_integer_range_is_422():
    """A list ID past the INTEGER limit is rejected before any query."""
    response = await _call("GET", f"/api/tier-lists/{2**31}")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_delete_tier_list_is_204():
    with ExitStack() as stack:
        _session(stack)
        delete = stack.enter_context(
            patch("dashboard.app.delete_tier_list", AsyncMock())
        )
        response = await _call("DELETE", "/api/tier-lists/3")
    assert response.status_code == 204
    delete.assert_awaited_once()


async def _put_placements(tiers, first=(1,), known=None):
    """PUT placements with mocks; return (response, replace mock)."""
    with ExitStack() as stack:
        ids = [i for v in tiers.values() for i in v] if isinstance(tiers, dict) else []
        _session(stack, first=first, scalar=len(ids) if known is None else known)
        replace = stack.enter_context(
            patch("dashboard.app.replace_tier_placements", AsyncMock())
        )
        response = await _call("PUT", "/api/tier-lists/3/placements", {"tiers": tiers})
    return response, replace


@pytest.mark.asyncio
async def test_put_placements_saves_ints_in_order():
    """IDs arrive as strings, are saved as ints in order, and come back as strings."""
    response, replace = await _put_placements({"S": [BIG_ID, "5"], "F": ["7"]})
    assert response.status_code == 200
    tiers = replace.await_args.args[2]
    assert tiers["S"] == [int(BIG_ID), 5]
    assert tiers["F"] == [7]
    assert tiers["A"] == []  # missing tiers are empty
    assert response.json()["tiers"]["S"] == [BIG_ID, "5"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tiers",
    [
        {"S": ["5"], "A": ["5"]},  # one Member in two tiers
        {"Z": ["5"]},  # not a tier
        {"S": [5]},  # numbers lose precision in JS; IDs must be strings
        {"S": ["abc"]},
        {"S": ["9999999999999999999"]},  # past BIGINT
    ],
)
async def test_put_placements_rejects_bad_bodies(tiers):
    response, replace = await _put_placements(tiers)
    assert response.status_code == 422
    replace.assert_not_awaited()


@pytest.mark.asyncio
async def test_put_placements_rejects_unknown_or_bot_members():
    """If any ID is not a human Member, nothing is saved."""
    response, replace = await _put_placements({"S": ["5", "6"]}, known=1)
    assert response.status_code == 422
    assert response.json()["detail"] == "Unknown Member in placements"
    replace.assert_not_awaited()


@pytest.mark.asyncio
async def test_put_placements_missing_list_is_404():
    response, replace = await _put_placements({"S": ["5"]}, first=None)
    assert response.status_code == 404
    replace.assert_not_awaited()


@pytest.mark.asyncio
async def test_put_placements_too_many_is_422():
    """The cap keeps the single INSERT under asyncpg's parameter limit."""
    ids = [str(i) for i in range(1, 5002)]
    response, replace = await _put_placements({"S": ids})
    assert response.status_code == 422
    replace.assert_not_awaited()
