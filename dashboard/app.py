"""FastAPI dashboard entry point."""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from dashboard.pdf_export import (
    EXPORT_MEDIA_TYPES,
    IMAGE_END_ANCHOR,
    IMAGE_PADDING_PX,
    ExportFormat,
    ExportUnavailableError,
    content_disposition,
    export_date,
    export_filename,
    fetch_avatars,
    render_pdf,
    render_png,
    tier_list_avatar_urls,
    tier_list_pdf_context,
    timeline_avatar_urls,
    timeline_pdf_context,
    wrapped_member_avatar_urls,
    wrapped_member_png_context,
    wrapped_server_avatar_urls,
    wrapped_server_png_context,
)
from dashboard.queries import (
    cutoff_from_range,
    empty_member_timeline,
    get_activity_heatmap,
    get_activity_over_time,
    get_all_members,
    get_awards,
    get_brainrot_leaderboard,
    get_brainrot_trend,
    get_catchphrase_lifespans,
    get_channel_activity,
    get_conversation_flow,
    get_digest,
    get_emoji_stats,
    get_member_timeline,
    get_overview,
    get_peak_hours,
    get_profanity_leaderboard,
    get_reaction_time_kings,
    get_sentiment_trend,
    get_sidebar_members,
    get_tier_list,
    get_tier_lists,
    get_timeline_start_year,
    get_top_brainrot_terms,
    get_top_users,
    get_top_words,
    get_unique_users_over_time,
    get_user_activity_over_time,
    get_user_brainrot_stats,
    get_user_catchphrase_lifespans,
    get_user_emoji_stats,
    get_user_message_count,
    get_user_peak_hours,
    get_user_top_profanity_words,
    get_user_top_words,
    get_user_vocabulary_diversity,
    get_vocabulary_diversity,
    get_word_cloud_data,
)
from dashboard.wrapped import (
    DEFAULT_WRAPPED_YEAR,
    get_member_wrapped,
    get_server_wrapped,
    get_wrapped_years,
)
from db.database import async_session
from db.models import TIERS, Member, TierList, TierValue, YearStatusValue
from db.operations import (
    clear_year_status,
    count_rankable_members,
    create_tier_list,
    delete_tier_list,
    rename_tier_list,
    replace_tier_placements,
    set_year_status,
)

_BASE = Path(__file__).parent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(title="Discord Analytics Dashboard")

app.mount("/static", StaticFiles(directory=str(_BASE / "static")), name="static")
templates = Jinja2Templates(directory=str(_BASE / "templates"))

_VALID_RANGES = {"7d", "30d", "90d"}

_EMPTY_CONTEXT = {
    "overview": {
        "total_messages": 0,
        "total_members": 0,
        "total_channels": 0,
        "messages_today": 0,
    },
    "top_users": [],
    "activity": [],
    "top_words": [],
    "emoji": {"total_emoji": 0, "msgs_with_emoji": 0, "top_emoji": []},
    "profanity": [],
    "heatmap": [],
    "awards": [],
    "vocabulary": [],
    "conversation_flow": [],
    "peak_hours": [],
    "reaction_time": [],
    "channel_activity": [],
    "digest": {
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
    "growth": [],
    "word_cloud": [],
    "sentiment": [],
    "catchphrases": {"phrases": [], "timelines": {}},
    "brainrot": [],
    "brainrot_terms": [],
    "brainrot_trend": [],
}


@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request, range: str = Query(default=None, alias="range")
) -> HTMLResponse:
    """Render the main dashboard page with analytics data."""
    active_range = range if range in _VALID_RANGES else None
    after = cutoff_from_range(active_range)
    try:
        async with async_session() as session:
            context = {
                "overview": await get_overview(session, after=after),
                "top_users": await get_top_users(session, after=after),
                "activity": await get_activity_over_time(session, after=after),
                "top_words": await get_top_words(session, after=after),
                "emoji": await get_emoji_stats(session, after=after),
                "profanity": await get_profanity_leaderboard(session, after=after),
                "heatmap": await get_activity_heatmap(session, after=after),
                "awards": await get_awards(session, after=after),
                "vocabulary": await get_vocabulary_diversity(session, after=after),
                "conversation_flow": await get_conversation_flow(session, after=after),
                "peak_hours": await get_peak_hours(session, after=after),
                "reaction_time": await get_reaction_time_kings(session, after=after),
                "channel_activity": await get_channel_activity(session, after=after),
                "digest": await get_digest(session),
                "growth": await get_unique_users_over_time(session, after=after),
                "word_cloud": await get_word_cloud_data(session, after=after),
                "sentiment": await get_sentiment_trend(session, after=after),
                "catchphrases": await get_catchphrase_lifespans(session, after=after),
                "brainrot": await get_brainrot_leaderboard(session, after=after),
                "brainrot_terms": await get_top_brainrot_terms(session, after=after),
                "brainrot_trend": await get_brainrot_trend(session, after=after),
            }
    except Exception:
        logger.exception("Failed to load dashboard data")
        context = dict(_EMPTY_CONTEXT)

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "title": "Discord Analytics",
            "active_range": active_range,
            "profanity_words_list": sorted(settings.load_profanity_words()),
            **context,
        },
    )


@app.get("/user", response_class=HTMLResponse)
async def user_page(request: Request) -> HTMLResponse:
    """Render the user stats page with a member dropdown."""
    try:
        async with async_session() as session:
            members = await get_all_members(session)
    except Exception:
        logger.exception("Failed to load user page data")
        members = []

    return templates.TemplateResponse(
        request=request,
        name="user.html",
        context={"title": "User Stats", "members": members},
    )


@app.get("/api/user/{member_id}")
async def user_stats_api(
    member_id: int, range: str | None = Query(default=None)
) -> dict:
    """Return per-user analytics as JSON."""
    async with async_session() as session:
        exists = await session.scalar(
            select(func.count()).select_from(Member).where(Member.id == member_id)
        )
        if not exists:
            raise HTTPException(status_code=404, detail="Member not found")

        active_range = range if range in _VALID_RANGES else None
        after = cutoff_from_range(active_range)

        try:
            return {
                "top_words": await get_user_top_words(session, member_id, after=after),
                "message_count": await get_user_message_count(
                    session, member_id, after=after
                ),
                "activity": await get_user_activity_over_time(
                    session, member_id, after=after
                ),
                "emoji_stats": await get_user_emoji_stats(
                    session, member_id, after=after
                ),
                "profanity_words": await get_user_top_profanity_words(
                    session, member_id, after=after
                ),
                "peak_hours": await get_user_peak_hours(
                    session, member_id, after=after
                ),
                "vocabulary": await get_user_vocabulary_diversity(
                    session, member_id, after=after
                ),
                "catchphrases": await get_user_catchphrase_lifespans(
                    session, member_id, after=after
                ),
                "brainrot_stats": await get_user_brainrot_stats(
                    session, member_id, after=after
                ),
            }
        except Exception:
            logger.exception("Failed to load user stats for member %d", member_id)
            return {
                "top_words": [],
                "message_count": 0,
                "activity": [],
                "profanity_words": [],
                "emoji_stats": {
                    "total_emoji": 0,
                    "msgs_with_emoji": 0,
                    "top_emoji": [],
                },
                "peak_hours": [],
                "vocabulary": {"ttr": 0, "unique_words": 0, "total_words": 0},
                "catchphrases": {"phrases": [], "timelines": {}},
                "brainrot_stats": {
                    "top_terms": [],
                    "repeated_msg_count": 0,
                    "total_keyword_hits": 0,
                },
            }


@app.get("/members", response_class=HTMLResponse)
async def members_page(request: Request) -> HTMLResponse:
    """Render the Member Timeline page."""
    try:
        async with async_session() as session:
            timeline = await get_member_timeline(session, settings.DISCORD_GUILD_ID)
    except Exception:
        logger.exception("Failed to load member timeline data")
        timeline = {**empty_member_timeline(), "error": True}

    return templates.TemplateResponse(
        request=request,
        name="members.html",
        context={"title": "Member Timeline", "timeline": timeline},
    )


class YearStatusBody(BaseModel):
    """Request body for setting a Member's Year Status."""

    status: YearStatusValue
    note: str | None = Field(default=None, max_length=200)

    @field_validator("note")
    @classmethod
    def _strip_note(cls, value: str | None) -> str | None:
        """Strip whitespace; an empty note becomes None."""
        if value is None:
            return None
        return value.strip() or None


# Path parameters are bounded so out-of-range values get a 422 instead of
# overflowing the BIGINT / INTEGER columns (which asyncpg reports as a 500).
MemberIdPath = Annotated[int, PathParam(ge=1, le=2**63 - 1)]
YearPath = Annotated[int, PathParam(ge=1, le=9999)]


async def _require_member(
    session: AsyncSession, member_id: int, allow_bot: bool
) -> None:
    """Raise 404 unless the member exists (and is not a bot, if required)."""
    stmt = select(func.count()).select_from(Member).where(Member.id == member_id)
    if not allow_bot:
        stmt = stmt.where(Member.is_bot.is_(False))
    if not await session.scalar(stmt):
        raise HTTPException(status_code=404, detail="Member not found")


async def _valid_year_range(session: AsyncSession) -> tuple[int, int]:
    """Return the (first, last) year the Member Timeline accepts."""
    first = await get_timeline_start_year(session, settings.DISCORD_GUILD_ID)
    return first, datetime.now(UTC).year


@app.put("/api/members/{member_id}/years/{year}")
async def put_year_status(
    member_id: MemberIdPath, year: YearPath, body: YearStatusBody
) -> dict:
    """Set a Member's Year Status for one year."""
    async with async_session() as session:
        await _require_member(session, member_id, allow_bot=False)
        first, last = await _valid_year_range(session)
        if not first <= year <= last:
            raise HTTPException(
                status_code=422, detail=f"Year must be between {first} and {last}"
            )
        await set_year_status(session, member_id, year, body.status, body.note)
        await session.commit()
    return {
        "member_id": str(member_id),
        "year": year,
        "status": body.status,
        "note": body.note,
    }


@app.delete("/api/members/{member_id}/years/{year}", status_code=204)
async def delete_year_status(member_id: MemberIdPath, year: YearPath) -> Response:
    """Clear a Member's Year Status for one year (idempotent)."""
    async with async_session() as session:
        await _require_member(session, member_id, allow_bot=True)
        await clear_year_status(session, member_id, year)
        await session.commit()
    return Response(status_code=204)


# ---- Tier List ---------------------------------------------------------------

ListIdPath = Annotated[int, PathParam(ge=1, le=2**31 - 1)]
MemberIdStr = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,18}$")]

# Each placement is 4 bind parameters in one INSERT; 5,000 keeps a full replace
# well under asyncpg's 32,767-parameter limit.
MAX_PLACEMENTS = 5000


class TierListNameBody(BaseModel):
    """Request body for creating or renaming a Tier List."""

    name: str = Field(min_length=1, max_length=80)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        """Strip whitespace before the length check, so blank names fail."""
        return value.strip() if isinstance(value, str) else value


class TierPlacementsBody(BaseModel):
    """Every placement on a Tier List: Tier -> Member IDs, best-ranked first.

    IDs are strings because snowflakes exceed JavaScript's safe integer range.
    Tiers left out are empty; Members not listed are Unranked.
    """

    tiers: dict[TierValue, list[MemberIdStr]]

    @model_validator(mode="after")
    def _check_ids(self) -> "TierPlacementsBody":
        """Reject duplicate, out-of-range or too many Member IDs."""
        ids = [member_id for ids in self.tiers.values() for member_id in ids]
        if len(ids) > MAX_PLACEMENTS:
            raise ValueError(f"At most {MAX_PLACEMENTS} placements")
        if len(set(ids)) != len(ids):
            raise ValueError("A Member can be in only one Tier")
        if any(int(member_id) > 2**63 - 1 for member_id in ids):
            raise ValueError("Member ID out of range")
        return self


_NAME_TAKEN = "A tier list with that name already exists"


async def _require_tier_list(
    session: AsyncSession, list_id: int, lock: bool = False
) -> None:
    """Raise 404 unless the Tier List exists; optionally lock its row."""
    stmt = select(TierList.id).where(TierList.id == list_id)
    if lock:
        stmt = stmt.with_for_update()
    if (await session.execute(stmt)).first() is None:
        raise HTTPException(status_code=404, detail="Tier list not found")


@app.get("/tier-list", response_class=HTMLResponse)
async def tier_list_page(request: Request) -> HTMLResponse:
    """Render the Tier List page."""
    data = {"members": [], "lists": [], "tiers": list(TIERS)}
    try:
        async with async_session() as session:
            data["members"] = await get_sidebar_members(session)
            data["lists"] = await get_tier_lists(session)
    except Exception:
        logger.exception("Failed to load tier list data")
        data = {"members": [], "lists": [], "tiers": list(TIERS), "error": True}

    return templates.TemplateResponse(
        request=request,
        name="tier_list.html",
        context={"title": "Tier List", "tier_data": data},
    )


@app.post("/api/tier-lists", status_code=201)
async def post_tier_list(body: TierListNameBody) -> dict:
    """Create an empty Tier List."""
    async with async_session() as session:
        try:
            list_id = await create_tier_list(session, body.name)
            await session.commit()
        except IntegrityError:
            raise HTTPException(status_code=409, detail=_NAME_TAKEN) from None
    return {"id": list_id, "name": body.name}


@app.get("/api/tier-lists/{list_id}")
async def get_tier_list_api(list_id: ListIdPath) -> dict:
    """Return a Tier List with its placements."""
    async with async_session() as session:
        tier_list = await get_tier_list(session, list_id)
    if tier_list is None:
        raise HTTPException(status_code=404, detail="Tier list not found")
    return tier_list


@app.patch("/api/tier-lists/{list_id}")
async def patch_tier_list(list_id: ListIdPath, body: TierListNameBody) -> dict:
    """Rename a Tier List."""
    async with async_session() as session:
        try:
            found = await rename_tier_list(session, list_id, body.name)
            await session.commit()
        except IntegrityError:
            raise HTTPException(status_code=409, detail=_NAME_TAKEN) from None
    if not found:
        raise HTTPException(status_code=404, detail="Tier list not found")
    return {"id": list_id, "name": body.name}


@app.delete("/api/tier-lists/{list_id}", status_code=204)
async def delete_tier_list_api(list_id: ListIdPath) -> Response:
    """Delete a Tier List and its placements (idempotent)."""
    async with async_session() as session:
        await delete_tier_list(session, list_id)
        await session.commit()
    return Response(status_code=204)


@app.put("/api/tier-lists/{list_id}/placements")
async def put_tier_placements(list_id: ListIdPath, body: TierPlacementsBody) -> dict:
    """Replace every placement on a Tier List."""
    tiers = {tier: [int(i) for i in body.tiers.get(tier, [])] for tier in TIERS}
    member_ids = [member_id for ids in tiers.values() for member_id in ids]
    async with async_session() as session:
        # Lock the list so two saves can't interleave their delete + insert.
        await _require_tier_list(session, list_id, lock=True)
        known = await count_rankable_members(session, member_ids) if member_ids else 0
        if known != len(member_ids):
            raise HTTPException(status_code=422, detail="Unknown Member in placements")
        await replace_tier_placements(session, list_id, tiers)
        await session.commit()
    return {
        "id": list_id,
        "tiers": {tier: [str(i) for i in ids] for tier, ids in tiers.items()},
    }


# ---- Export PDF / PNG ------------------------------------------------------------


class _ExportLimiter:
    """Bound the work unauthenticated export requests can start.

    ``request()`` admits at most ``max_requests`` exports at once (DB queries,
    avatar downloads, rendering); the rest get 503 straight away instead of
    queueing without limit. ``run()`` renders at most ``max_renders`` at once,
    and a render keeps its slot until its thread finishes, even if the client
    disconnects (a cancelled ``to_thread`` doesn't stop the thread).
    """

    def __init__(self, max_renders: int, max_requests: int) -> None:
        self._renders = asyncio.Semaphore(max_renders)
        self._max_requests = max_requests
        self.in_flight = 0

    @contextlib.contextmanager
    def request(self):
        if self.in_flight >= self._max_requests:
            raise HTTPException(
                status_code=503,
                detail="Too many exports at once. Try again in a moment.",
                headers={"Retry-After": "5"},
            )
        self.in_flight += 1
        try:
            yield
        finally:
            self.in_flight -= 1

    async def run(self, func, *args):
        """Run blocking ``func(*args)`` in a worker thread, in a render slot."""
        await self._renders.acquire()
        task = asyncio.ensure_future(asyncio.to_thread(func, *args))
        task.add_done_callback(self._finished)
        # shield: cancelling the request must not free the slot early.
        return await asyncio.shield(task)

    def _finished(self, task: asyncio.Task) -> None:
        self._renders.release()
        if not task.cancelled():
            task.exception()  # mark it retrieved: the request may be gone


# Renders are CPU-heavy (a PNG also rasterises) and the endpoints have no auth.
_EXPORTS = _ExportLimiter(max_renders=2, max_requests=6)


async def _export_download(
    template: str, context: dict, fmt: ExportFormat, filename: str
) -> Response:
    """Render a ``templates/pdf/`` template and return it as a PDF or PNG."""
    if fmt == "png":
        context = context | {
            "image": True,
            "image_padding": IMAGE_PADDING_PX,
            "image_end_anchor": IMAGE_END_ANCHOR,
        }
    html = templates.env.get_template(template).render(**context)
    render = render_png if fmt == "png" else render_pdf
    try:
        # Rendering is CPU-bound and synchronous: keep it off the event loop.
        body = await _EXPORTS.run(render, html)
    except ExportUnavailableError:
        logger.exception("Export is unavailable (are Pango and pypdfium2 installed?)")
        raise HTTPException(
            status_code=503, detail="Export isn’t available on this server"
        ) from None
    return Response(
        content=body,
        media_type=EXPORT_MEDIA_TYPES[fmt],
        headers={
            "Content-Disposition": content_disposition(filename),
            "Cache-Control": "no-store",
        },
    )


@app.get("/members/export.{fmt}")
async def export_member_timeline(fmt: ExportFormat) -> Response:
    """Download the Member Timeline (years with a Year Status) as a PDF or PNG."""
    with _EXPORTS.request():
        async with async_session() as session:
            timeline = await get_member_timeline(session, settings.DISCORD_GUILD_ID)
        avatars = await fetch_avatars(timeline_avatar_urls(timeline))
        day = export_date()
        return await _export_download(
            "pdf/member_timeline.html",
            timeline_pdf_context(timeline, avatars, day),
            fmt,
            export_filename("Member Timeline", day.isoformat(), ext=fmt),
        )


@app.get("/tier-list/{list_id}/export.{fmt}")
async def export_tier_list(list_id: ListIdPath, fmt: ExportFormat) -> Response:
    """Download one Tier List as a PDF or PNG."""
    with _EXPORTS.request():
        async with async_session() as session:
            tier_list = await get_tier_list(session, list_id)
            if tier_list is None:
                raise HTTPException(status_code=404, detail="Tier list not found")
            members = await get_sidebar_members(session)
        avatars = await fetch_avatars(tier_list_avatar_urls(tier_list, members))
        day = export_date()
        return await _export_download(
            "pdf/tier_list.html",
            tier_list_pdf_context(tier_list, members, avatars, day),
            fmt,
            export_filename("Tier List", tier_list["name"], day.isoformat(), ext=fmt),
        )


# ---- Wrapped Slideshow -------------------------------------------------------

WrappedYearPath = Annotated[int, PathParam(ge=2015, le=2100)]


@app.get("/wrapped", response_class=HTMLResponse)
async def wrapped_page(
    request: Request,
    year: int | None = Query(default=None, ge=2015, le=2100),
    member_id: str | None = Query(default=None),
) -> HTMLResponse:
    """Render the interactive Wrapped slideshow page (Server + Personal)."""
    try:
        async with async_session() as session:
            years = await get_wrapped_years(session)
            members = await get_all_members(session)
    except Exception:
        logger.exception("Failed to load Wrapped page metadata")
        years = [DEFAULT_WRAPPED_YEAR]
        members = []

    selected_year = (
        year
        if year in years
        else (DEFAULT_WRAPPED_YEAR if DEFAULT_WRAPPED_YEAR in years else years[0])
    )
    # Serialize member IDs as strings because Discord snowflakes exceed JS safe ints.
    members_payload = [{**m, "id": str(m["id"])} for m in members]
    return templates.TemplateResponse(
        request=request,
        name="wrapped.html",
        context={
            "title": f"{selected_year} Wrapped",
            "years": years,
            "selected_year": selected_year,
            "members": members_payload,
            "initial_member_id": member_id or "",
        },
    )


@app.get("/api/wrapped/{year}")
async def server_wrapped_api(year: WrappedYearPath) -> dict:
    """Return full-year server-wide Wrapped stats as JSON."""
    async with async_session() as session:
        return await get_server_wrapped(session, year)


@app.get("/api/wrapped/{year}/member/{member_id}")
async def member_wrapped_api(year: WrappedYearPath, member_id: MemberIdPath) -> dict:
    """Return full-year personalized Wrapped stats for one Member as JSON."""
    async with async_session() as session:
        data = await get_member_wrapped(session, member_id, year)
    if data is None:
        raise HTTPException(status_code=404, detail="Member not found")
    return data


@app.get("/wrapped/{year}/export.png")
async def export_server_wrapped_png(year: WrappedYearPath) -> Response:
    """Download the Server-Wide Wrapped poster for ``year`` as a PNG."""
    with _EXPORTS.request():
        async with async_session() as session:
            data = await get_server_wrapped(session, year)
        avatars = await fetch_avatars(wrapped_server_avatar_urls(data))
        day = export_date()
        return await _export_download(
            "pdf/wrapped_server.html",
            wrapped_server_png_context(data, avatars, day),
            "png",
            export_filename("Server Wrapped", str(year), day.isoformat(), ext="png"),
        )


@app.get("/wrapped/{year}/member/{member_id}/export.png")
async def export_member_wrapped_png(
    year: WrappedYearPath, member_id: MemberIdPath
) -> Response:
    """Download one Member's Personal Wrapped poster for ``year`` as a PNG."""
    with _EXPORTS.request():
        async with async_session() as session:
            data = await get_member_wrapped(session, member_id, year)
        if data is None:
            raise HTTPException(status_code=404, detail="Member not found")
        avatars = await fetch_avatars(wrapped_member_avatar_urls(data))
        day = export_date()
        member_name = data["member"]["display_name"]
        return await _export_download(
            "pdf/wrapped_member.html",
            wrapped_member_png_context(data, avatars, day),
            "png",
            export_filename(
                "Wrapped", str(year), member_name, day.isoformat(), ext="png"
            ),
        )


@app.get("/health")
async def health() -> dict:
    """Health check endpoint for monitoring."""
    return {"status": "ok"}


def main() -> None:
    """Start the dashboard server."""
    logger.info(
        "Starting dashboard on %s:%s", settings.DASHBOARD_HOST, settings.DASHBOARD_PORT
    )
    uvicorn.run(
        "dashboard.app:app",
        host=settings.DASHBOARD_HOST,
        port=settings.DASHBOARD_PORT,
        reload=False,
    )


if __name__ == "__main__":
    main()
