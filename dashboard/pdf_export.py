"""Direct PDF downloads for the Member Timeline and Tier List.

The server renders a print-only Jinja2 template (``templates/pdf/``) to PDF with
WeasyPrint. Avatars are fetched up front, in parallel and only from Discord's
CDN, then embedded as ``data:`` URIs, so WeasyPrint itself never touches the
network (its URL fetcher only allows ``data:``).

WeasyPrint needs Pango (installed in the Docker image). Without it,
``render_pdf`` raises ``PdfUnavailableError`` and the route answers 503.
"""

import asyncio
import base64
import re
from collections.abc import Iterable
from datetime import date, datetime
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import httpx

from db.models import TIERS, YEAR_STATUSES

AVATAR_HOST = "cdn.discordapp.com"
AVATAR_SIZE = 128  # px; cards show avatars at 28-40pt
AVATAR_MAX_BYTES = 512 * 1024
AVATAR_TIMEOUT = 5.0  # seconds, per connect/read
AVATAR_TOTAL_TIMEOUT = 10.0  # seconds, whole download of one avatar
AVATAR_CONCURRENCY = 16
AVATAR_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})

# Same zone as the dashboard's hour-of-day analytics.
EXPORT_TZ = ZoneInfo("US/Pacific")

YEAR_STATUS_LABELS = {
    "active": "Active",
    "inactive": "Inactive",
    "not_relevant": "Not Relevant",
}

# Characters that aren't allowed (or are awkward) in file names.
_UNSAFE_FILENAME = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]+')


class PdfUnavailableError(RuntimeError):
    """WeasyPrint or the system libraries it needs (Pango) are missing."""


# ---- Avatars -----------------------------------------------------------------


def avatar_fetch_url(url: str | None) -> str | None:
    """Return the URL to fetch for a stored avatar URL, or None to skip it.

    Only HTTPS URLs on Discord's CDN are fetched (avatar URLs come from the
    database, so this keeps the export from requesting arbitrary hosts), and
    they are asked for at ``AVATAR_SIZE`` instead of the stored 1024px.
    """
    if not url or "\\" in url:  # backslashes parse differently per URL parser
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "https"
        or parts.hostname != AVATAR_HOST
        or port is not None
        or parts.username is not None
        or parts.password is not None
    ):
        return None
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "size"]
    query.append(("size", str(AVATAR_SIZE)))
    return urlunsplit(parts._replace(query=urlencode(query), fragment=""))


async def _fetch_avatar(
    client: httpx.AsyncClient, limit: asyncio.Semaphore, url: str
) -> str | None:
    """Download one avatar as a ``data:`` URI; None on any failure.

    The client timeout applies per connect/read, so a whole-download limit
    stops a slow-drip response from holding the export up.
    """
    async with limit:
        try:
            async with asyncio.timeout(AVATAR_TOTAL_TIMEOUT):
                async with client.stream("GET", url) as resp:
                    ctype = resp.headers.get("content-type", "")
                    ctype = ctype.split(";")[0].strip()
                    if resp.status_code != 200 or ctype not in AVATAR_TYPES:
                        return None
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > AVATAR_MAX_BYTES:
                            return None
        except (httpx.HTTPError, TimeoutError):
            return None
    return f"data:{ctype};base64,{base64.b64encode(bytes(body)).decode('ascii')}"


async def fetch_avatars(
    urls: Iterable[str | None], transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, str]:
    """Fetch avatars in parallel; map each stored URL to a ``data:`` URI.

    URLs that are skipped or fail are left out, and the template falls back
    to the Member's initial. ``transport`` is for tests.
    """
    targets = {}
    for url in urls:
        fetch_url = avatar_fetch_url(url)
        if fetch_url:
            targets[url] = fetch_url
    if not targets:
        return {}
    limit = asyncio.Semaphore(AVATAR_CONCURRENCY)
    async with httpx.AsyncClient(
        timeout=AVATAR_TIMEOUT, follow_redirects=False, transport=transport
    ) as client:
        results = await asyncio.gather(
            *(_fetch_avatar(client, limit, u) for u in targets.values())
        )
    return {
        original: data
        for original, data in zip(targets, results, strict=True)
        if data is not None
    }


# ---- Context builders ----------------------------------------------------------


def export_date() -> date:
    """Today in the dashboard's time zone (US/Pacific)."""
    return datetime.now(EXPORT_TZ).date()


def _exported_label(day: date) -> str:
    return f"Exported {day:%b} {day.day}, {day.year}"


def _card(member: dict, avatars: dict[str, str]) -> dict:
    """What a PDF card shows for one Member."""
    name = member["display_name"]
    return {
        "name": name,
        "initial": name[:1].upper() or "?",
        "avatar": avatars.get(member["avatar_url"]) if member["avatar_url"] else None,
        "departed": member["departed"],
    }


def tier_list_avatar_urls(tier_list: dict, members: list[dict]) -> list[str]:
    """Avatar URLs of the Members placed on ``tier_list``."""
    placed = {mid for ids in tier_list["tiers"].values() for mid in ids}
    return [m["avatar_url"] for m in members if m["id"] in placed and m["avatar_url"]]


def tier_list_pdf_context(
    tier_list: dict, members: list[dict], avatars: dict[str, str], day: date
) -> dict:
    """Template context for ``pdf/tier_list.html``: every Tier, S first.

    Members no longer in the roster query (e.g. bots) are skipped, the same
    way the page drops them.
    """
    by_id = {m["id"]: m for m in members}
    tiers = []
    for tier in TIERS:
        ids = tier_list["tiers"].get(tier, [])
        cards = [_card(by_id[mid], avatars) for mid in ids if mid in by_id]
        tiers.append({"tier": tier, "members": cards})
    return {
        "title": "Tier List",
        "subtitle": tier_list["name"],
        "exported": _exported_label(day),
        "tiers": tiers,
        "ranked": sum(len(t["members"]) for t in tiers),
    }


def timeline_avatar_urls(timeline: dict) -> list[str]:
    """Avatar URLs of the Members with at least one Year Status."""
    placed = {s["member_id"] for s in timeline["statuses"]}
    return [
        m["avatar_url"]
        for m in timeline["members"]
        if m["id"] in placed and m["avatar_url"]
    ]


def timeline_pdf_context(timeline: dict, avatars: dict[str, str], day: date) -> dict:
    """Template context for ``pdf/member_timeline.html``.

    Only years with at least one Year Status are included, oldest first; in
    each, the three Year Statuses in order, Members sorted by name.
    """
    by_id = {m["id"]: m for m in timeline["members"]}
    joined: dict[int, int] = {}
    for m in timeline["members"]:
        if m["group_year"] is not None:
            joined[m["group_year"]] = joined.get(m["group_year"], 0) + 1

    placed: dict[int, dict[str, list[dict]]] = {}
    for s in timeline["statuses"]:
        member = by_id.get(s["member_id"])
        if member is None:
            continue
        counts = timeline["message_counts"].get(s["member_id"], {})
        card = _card(member, avatars)
        card["messages"] = counts.get(str(s["year"]), 0)
        card["note"] = s["note"] or ""
        placed.setdefault(s["year"], {}).setdefault(s["status"], []).append(card)

    years = []
    for year in sorted(placed):
        zones = []
        for status in YEAR_STATUSES:
            cards = sorted(
                placed[year].get(status, []), key=lambda c: c["name"].casefold()
            )
            zones.append(
                {
                    "status": status,
                    "label": YEAR_STATUS_LABELS[status],
                    "members": cards,
                }
            )
        years.append({"year": year, "joined": joined.get(year, 0), "zones": zones})
    return {
        "title": "Member Timeline",
        "subtitle": "",
        "exported": _exported_label(day),
        "years": years,
    }


# ---- Rendering and the download --------------------------------------------------


def export_filename(*parts: str) -> str:
    """``"Tier List - Funniest - 2026-12-07.pdf"``, safe as a file name."""
    cleaned = [_UNSAFE_FILENAME.sub("-", p).strip(" .-") for p in parts]
    return " - ".join(p for p in cleaned if p) + ".pdf"


def content_disposition(filename: str) -> str:
    """An ``attachment`` header with an ASCII fallback and the UTF-8 name.

    ``filename*`` (RFC 6266 / 5987) carries emoji or CJK list names; older
    clients use the plain ``filename``, where they become ``_``.
    """
    fallback = "".join(
        c if " " <= c <= "~" and c not in '"\\' else "_" for c in filename
    )
    return (
        f'attachment; filename="{fallback}"; '
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )


def render_pdf(html: str) -> bytes:
    """Render ``html`` to PDF bytes. Blocking: run it in a worker thread.

    Raises ``PdfUnavailableError`` if WeasyPrint can't load.
    """
    try:
        from weasyprint import HTML
        from weasyprint.urls import URLFetcher
    except (ImportError, OSError) as exc:  # OSError: Pango libraries missing
        raise PdfUnavailableError(str(exc)) from exc
    # Everything the template needs is inline; never fetch from the network.
    fetcher = URLFetcher(allowed_protocols={"data"})
    return HTML(string=html, url_fetcher=fetcher).write_pdf()
