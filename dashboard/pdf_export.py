"""Direct PDF and PNG downloads for the Member Timeline and Tier List.

The server renders a print-only Jinja2 template (``templates/pdf/``) to PDF with
WeasyPrint. Avatars are fetched up front, in parallel and only from Discord's
CDN, then embedded as ``data:`` URIs, so WeasyPrint itself never touches the
network (its URL fetcher only allows ``data:``).

A PNG is the same template laid out as one tall page (``image=True``), rendered
to PDF and rasterised with pypdfium2, cropped to where the content ends.

WeasyPrint needs Pango (installed in the Docker image). Without it, the render
functions raise ``ExportUnavailableError`` and the route answers 503.
"""

import asyncio
import base64
import io
import logging
import math
import re
import threading
from collections.abc import Iterable
from datetime import date, datetime
from typing import Literal
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import httpx

from db.models import TIERS, YEAR_STATUSES

logger = logging.getLogger(__name__)

AVATAR_HOST = "cdn.discordapp.com"
AVATAR_SIZE = 128  # px; cards show avatars at 28-40pt
AVATAR_MAX_BYTES = 512 * 1024
AVATAR_TIMEOUT = 5.0  # seconds, per connect/read
AVATAR_TOTAL_TIMEOUT = 10.0  # seconds, whole download of one avatar
AVATAR_CONCURRENCY = 16
AVATAR_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})

# Same zone as the dashboard's hour-of-day analytics.
EXPORT_TZ = ZoneInfo("US/Pacific")

ExportFormat = Literal["pdf", "png"]
EXPORT_MEDIA_TYPES: dict[str, str] = {"pdf": "application/pdf", "png": "image/png"}

# PNG layout: the template's padding (CSS px) and the element marking where the
# content ends; the image is cropped just below it.
IMAGE_PADDING_PX = 32
IMAGE_END_ANCHOR = "export-end"
IMAGE_SCALE = 2.0  # image pixels per CSS pixel (sharp on high-DPI screens)
IMAGE_MAX_PIXELS = 25_000_000  # ~75 MB as RGB; past this the scale shrinks
_PT_PER_PX = 0.75  # PDF points per CSS pixel

# pdfium is not thread-safe, and renders run in worker threads.
_PDFIUM_LOCK = threading.Lock()

YEAR_STATUS_LABELS = {
    "active": "Active",
    "inactive": "Inactive",
    "not_relevant": "Not Relevant",
}

# Characters that aren't allowed (or are awkward) in file names.
_UNSAFE_FILENAME = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]+')
_CUSTOM_EMOJI_RE = re.compile(r"^<a?:([a-zA-Z0-9_]+):[0-9]+>$")


class ExportUnavailableError(RuntimeError):
    """WeasyPrint, Pango or pypdfium2 is missing, so exports can't render."""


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


def _clean_emoji_label(raw: str) -> str:
    """Turn custom Discord emoji ``<:name:123>`` into ``:name:`` for offline PNGs."""
    match = _CUSTOM_EMOJI_RE.match(raw or "")
    if match:
        return f":{match.group(1)}:"
    return raw or ""


def _wrapped_avatar_card(
    name: str, avatar_url: str | None, avatars: dict[str, str]
) -> dict:
    return {
        "name": name,
        "initial": (name[:1].upper() or "?") if name else "?",
        "avatar": avatars.get(avatar_url) if avatar_url else None,
    }


def _monthly_bars(monthly: list[dict], busiest_month: dict | None) -> list[dict]:
    max_val = max((m.get("count", 0) for m in monthly), default=0) or 1
    peak_m = busiest_month.get("month") if busiest_month else None
    return [
        {
            "label": m["label"],
            "count": m["count"],
            "height_pct": max(4, round(m["count"] / max_val * 100))
            if m["count"] > 0
            else 2,
            "is_peak": peak_m is not None and m["month"] == peak_m,
        }
        for m in monthly
    ]


def wrapped_server_avatar_urls(data: dict) -> list[str]:
    """Collect Discord avatar URLs referenced in a Server Wrapped PNG export."""
    urls: list[str] = []
    for u in data.get("people", {}).get("top_chatters", [])[:5]:
        if u.get("avatar_url"):
            urls.append(u["avatar_url"])
    hof = data.get("hall_of_fame", {})
    for msg in hof.get("most_reacted_messages", [])[:2]:
        if msg.get("author_avatar"):
            urls.append(msg["author_avatar"])
    if (hof.get("funniest_member") or {}).get("avatar_url"):
        urls.append(hof["funniest_member"]["avatar_url"])
    for pair in data.get("connections", {}).get("chat_soulmates", [])[:3]:
        for key in ("member_a", "member_b"):
            url = (pair.get(key) or {}).get("avatar_url")
            if url:
                urls.append(url)
    for award in data.get("awards", [])[:6]:
        if award.get("member_avatar"):
            urls.append(award["member_avatar"])
    return urls


def wrapped_member_avatar_urls(data: dict) -> list[str]:
    """Collect Discord avatar URLs referenced in a Personal Wrapped PNG export."""
    urls: list[str] = []
    member = data.get("member") or {}
    if member.get("avatar_url"):
        urls.append(member["avatar_url"])
    soulmate = (data.get("inner_circle") or {}).get("soulmate") or {}
    if soulmate.get("avatar_url"):
        urls.append(soulmate["avatar_url"])
    return urls


def wrapped_server_png_context(data: dict, avatars: dict[str, str], day: date) -> dict:
    """Template context for ``pdf/wrapped_server.html``."""
    year = data["year"]
    ov = data.get("overview", {})
    rh = data.get("rhythm", {})
    ch = data.get("channels", {})
    lang = data.get("language", {})
    hof = data.get("hall_of_fame", {})
    conn = data.get("connections", {})

    top_chatters_raw = data.get("people", {}).get("top_chatters", [])[:5]
    max_user = top_chatters_raw[0]["count"] if top_chatters_raw else 1
    top_chatters = [
        {
            **_wrapped_avatar_card(u["display_name"], u.get("avatar_url"), avatars),
            "count": u["count"],
            "share_pct": u.get("share_pct", 0),
            "departed": u.get("departed", False),
            "bar_pct": max(8, round(u["count"] / max(1, max_user) * 100)),
        }
        for u in top_chatters_raw
    ]

    top_channels_raw = ch.get("top_channels", [])[:5]
    max_ch = top_channels_raw[0]["count"] if top_channels_raw else 1
    top_channels = [
        {
            "name": c["name"],
            "count": c["count"],
            "share_pct": c.get("share_pct", 0),
            "bar_pct": max(8, round(c["count"] / max(1, max_ch) * 100)),
        }
        for c in top_channels_raw
    ]

    emoji_source = lang.get("top_reaction_emoji") or lang.get("top_emoji") or []
    top_emoji = [
        {"emoji": _clean_emoji_label(e["emoji"]), "count": e["count"]}
        for e in emoji_source[:8]
    ]

    most_reacted = [
        {
            **_wrapped_avatar_card(m["author_name"], m.get("author_avatar"), avatars),
            "channel_name": m["channel_name"],
            "date": m["date"],
            "content": m["content"],
            "reaction_count": m["reaction_count"],
            "reactions": [
                {"emoji": _clean_emoji_label(rx["emoji"]), "count": rx["count"]}
                for rx in m.get("reactions", [])[:5]
            ],
        }
        for m in hof.get("most_reacted_messages", [])[:2]
    ]

    soulmates = [
        {
            "member_a": _wrapped_avatar_card(
                p["member_a"]["display_name"],
                p["member_a"].get("avatar_url"),
                avatars,
            ),
            "member_b": _wrapped_avatar_card(
                p["member_b"]["display_name"],
                p["member_b"].get("avatar_url"),
                avatars,
            ),
            "count": p["count"],
        }
        for p in conn.get("chat_soulmates", [])[:3]
    ]

    awards = [
        {
            "title": a["title"],
            "icon": a["icon"],
            "member_name": a["member_name"],
            "detail": a["detail"],
        }
        for a in data.get("awards", [])[:6]
    ]

    return {
        "title": f"Server {year} Wrapped",
        "year": year,
        "exported": _exported_label(day),
        "persona": data.get("persona", {}),
        "overview": ov,
        "rhythm": rh,
        "monthly_bars": _monthly_bars(
            rh.get("monthly_activity", []), rh.get("busiest_month")
        ),
        "top_chatters": top_chatters,
        "top_channels": top_channels,
        "top_threads": ch.get("top_threads", [])[:4],
        "top_words": lang.get("top_words", [])[:10],
        "top_emoji": top_emoji,
        "emoji_heading": (
            "Top Reaction Emoji"
            if lang.get("top_reaction_emoji")
            else "Top Message Emoji"
        ),
        "top_catchphrases": lang.get("top_catchphrases", [])[:4],
        "brainrot_champion": lang.get("brainrot_champion"),
        "profanity_champion": lang.get("profanity_champion"),
        "most_reacted_messages": most_reacted,
        "funniest_member": hof.get("funniest_member"),
        "longest_message": hof.get("longest_message"),
        "top_domains": hof.get("top_domains", [])[:5],
        "soulmates": soulmates,
        "soulmates_label": (
            "replies" if conn.get("soulmates_source") == "replies" else "exchanges"
        ),
        "most_pinged": (conn.get("most_pinged") or [None])[0],
        "biggest_pinger": conn.get("biggest_pinger"),
        "awards": awards,
    }


def wrapped_member_png_context(data: dict, avatars: dict[str, str], day: date) -> dict:
    """Template context for ``pdf/wrapped_member.html``."""
    year = data["year"]
    member_raw = data.get("member", {})
    member = {
        **_wrapped_avatar_card(
            member_raw.get("display_name", "Unknown"),
            member_raw.get("avatar_url"),
            avatars,
        ),
        "joined_at": member_raw.get("joined_at"),
        "departed": member_raw.get("departed", False),
    }

    ov = data.get("overview", {})
    rh = data.get("rhythm", {})
    ch = data.get("channels", {})
    lang = data.get("language", {})
    ic = data.get("inner_circle", {})
    hof = data.get("hall_of_fame", {})
    ex = data.get("extras", {})

    top_channels_raw = ch.get("top_channels", [])[:5]
    max_ch = top_channels_raw[0]["count"] if top_channels_raw else 1
    top_channels = [
        {
            "name": c["name"],
            "is_thread": c.get("is_thread", False),
            "count": c["count"],
            "share_pct": c.get("share_pct", 0),
            "bar_pct": max(8, round(c["count"] / max(1, max_ch) * 100)),
        }
        for c in top_channels_raw
    ]

    soulmate_raw = ic.get("soulmate")
    soulmate = (
        {
            **_wrapped_avatar_card(
                soulmate_raw["display_name"],
                soulmate_raw.get("avatar_url"),
                avatars,
            ),
            "count": soulmate_raw["count"],
        }
        if soulmate_raw
        else None
    )

    best_raw = hof.get("most_reacted_message")
    most_reacted_message = (
        {
            "channel_name": best_raw["channel_name"],
            "date": best_raw["date"],
            "content": best_raw["content"],
            "reaction_count": best_raw["reaction_count"],
            "reactions": [
                {"emoji": _clean_emoji_label(rx["emoji"]), "count": rx["count"]}
                for rx in best_raw.get("reactions", [])[:5]
            ],
        }
        if best_raw
        else None
    )

    return {
        "title": f"{member['name']}'s {year} Wrapped",
        "year": year,
        "exported": _exported_label(day),
        "member": member,
        "persona": data.get("persona", {}),
        "overview": ov,
        "rhythm": rh,
        "monthly_bars": _monthly_bars(
            rh.get("monthly_activity", []), rh.get("busiest_month")
        ),
        "top_channels": top_channels,
        "channels_visited": ch.get("channels_visited", 0),
        "top_words": lang.get("top_words", [])[:8],
        "unique_words": lang.get("unique_words", 0),
        "top_emoji": [
            {"emoji": _clean_emoji_label(e["emoji"]), "count": e["count"]}
            for e in lang.get("top_emoji", [])[:6]
        ],
        "brainrot_hits": lang.get("brainrot_hits", 0),
        "top_brainrot_term": (lang.get("top_brainrot_terms") or [None])[0],
        "profanity_count": lang.get("profanity_count", 0),
        "top_profanity_word": lang.get("top_profanity_word"),
        "top_domains": lang.get("top_domains", [])[:4],
        "soulmate": soulmate,
        "circle_label": (
            "direct replies" if ic.get("source") == "replies" else "exchanges"
        ),
        "top_buddies": ic.get("top_buddies", [])[:3],
        "most_pinged_by": (ic.get("most_pinged_by") or [None])[0],
        "most_pinged": (ic.get("most_pinged") or [None])[0],
        "total_reactions_received": hof.get("total_reactions_received", 0),
        "top_reactions_received": [
            {"emoji": _clean_emoji_label(rx["emoji"]), "count": rx["count"]}
            for rx in hof.get("top_reactions_received", [])[:6]
        ],
        "most_reacted_message": most_reacted_message,
        "longest_message": hof.get("longest_message"),
        "year_status": ex.get("year_status"),
        "tier_placements": ex.get("tier_placements", [])[:6],
    }


# ---- Rendering and the download --------------------------------------------------


def export_filename(*parts: str, ext: ExportFormat = "pdf") -> str:
    """``"Tier List - Funniest - 2026-12-07.pdf"``, safe as a file name."""
    cleaned = [_UNSAFE_FILENAME.sub("-", p).strip(" .-") for p in parts]
    return " - ".join(p for p in cleaned if p) + "." + ext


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


def _weasyprint_document(html: str):
    """Lay out ``html`` with WeasyPrint, which may only read ``data:`` URIs."""
    try:
        from weasyprint import HTML
        from weasyprint.urls import URLFetcher
    except (ImportError, OSError) as exc:  # OSError: Pango libraries missing
        raise ExportUnavailableError(str(exc)) from exc
    # Everything the template needs is inline; never fetch from the network.
    fetcher = URLFetcher(allowed_protocols={"data"})
    return HTML(string=html, url_fetcher=fetcher).render()


def render_pdf(html: str) -> bytes:
    """Render ``html`` to PDF bytes. Blocking: run it in a worker thread.

    Raises ``ExportUnavailableError`` if WeasyPrint can't load.
    """
    return _weasyprint_document(html).write_pdf()


def render_png(html: str) -> bytes:
    """Render ``html`` (a template rendered with ``image=True``) to PNG bytes.

    Blocking: run it in a worker thread. Raises ``ExportUnavailableError`` if
    WeasyPrint or pypdfium2 can't load.
    """
    document = _weasyprint_document(html)
    end = document.pages[-1].anchors.get(IMAGE_END_ANCHOR)
    if end is None:
        # A template bug (no #export-end): don't return a 200in blank image.
        logger.warning(
            "PNG export has no #%s marker; trimming instead", IMAGE_END_ANCHOR
        )
        return rasterize_pdf(document.write_pdf(), trim=True)
    # Content height on the last page, in CSS px.
    return rasterize_pdf(document.write_pdf(), end[1] + IMAGE_PADDING_PX)


def rasterize_pdf(
    pdf: bytes, last_page_height_px: float | None = None, *, trim: bool = False
) -> bytes:
    """Stack the pages of ``pdf`` into one PNG, top to bottom.

    The last page is cut off ``last_page_height_px`` (CSS px) from its top, so
    a tall single page ends where its content does. ``trim`` instead cuts the
    blank (white) space below the last non-white pixel.
    """
    try:
        import PIL  # noqa: F401  (bitmap.to_pil, _stack and _trim_bottom need it)
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise ExportUnavailableError(str(exc)) from exc

    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(pdf)
        try:
            sizes = [doc.get_page_size(i) for i in range(len(doc))]
            crops = [0.0] * len(sizes)
            if last_page_height_px is not None:
                height = sizes[-1][1]
                crops[-1] = max(0.0, height - last_page_height_px * _PT_PER_PX)
            # Image pixels per PDF point; shrink it if the image would be huge.
            scale = IMAGE_SCALE / _PT_PER_PX
            area = sum(w * (h - c) for (w, h), c in zip(sizes, crops, strict=True))
            if area * scale * scale > IMAGE_MAX_PIXELS:
                scale = math.sqrt(IMAGE_MAX_PIXELS / area)
            parts = []
            for i, crop in enumerate(crops):
                page = doc[i]
                try:
                    bitmap = page.render(scale=scale, crop=(0, crop, 0, 0))
                    try:
                        # convert() copies, so the pdfium buffer can go at once.
                        parts.append(bitmap.to_pil().convert("RGB"))
                    finally:
                        bitmap.close()
                finally:
                    page.close()
        finally:
            doc.close()

    image = parts[0] if len(parts) == 1 else _stack(parts)
    del parts  # _stack drained it; drop the last reference before encoding
    if trim:
        image = _trim_bottom(image, round(IMAGE_PADDING_PX * scale * _PT_PER_PX))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _stack(parts: list):
    """Paste images top to bottom onto one white image, emptying ``parts``.

    Each part is released once pasted, so the peak is about one full image
    plus one page rather than two full images.
    """
    from PIL import Image

    width = max(p.width for p in parts)
    image = Image.new("RGB", (width, sum(p.height for p in parts)), "white")
    top = 0
    while parts:
        part = parts.pop(0)
        image.paste(part, (0, top))
        top += part.height
    return image


def _trim_bottom(image, padding: int):
    """Crop white space below the content, keeping ``padding`` pixels of it."""
    from PIL import ImageOps

    # Invert so white is 0, then ignore near-white noise (anti-aliasing).
    ink = ImageOps.invert(image.convert("L")).point(lambda v: 255 if v > 16 else 0)
    box = ink.getbbox()
    if box is None:
        return image
    return image.crop((0, 0, image.width, min(image.height, box[3] + padding)))
