"""Tests for Export PDF/PNG: avatars, context, file names, rendering and routes."""

import asyncio
import base64
import io
import sys
import threading
from contextlib import ExitStack
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
import pypdfium2 as pdfium
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image, ImageDraw

from dashboard import app as app_module
from dashboard import pdf_export
from dashboard.app import _ExportLimiter, app, templates
from dashboard.pdf_export import (
    AVATAR_MAX_BYTES,
    IMAGE_END_ANCHOR,
    IMAGE_PADDING_PX,
    IMAGE_SCALE,
    ExportUnavailableError,
    avatar_fetch_url,
    content_disposition,
    export_filename,
    fetch_avatars,
    rasterize_pdf,
    render_pdf,
    render_png,
    tier_list_avatar_urls,
    tier_list_pdf_context,
    timeline_avatar_urls,
    timeline_pdf_context,
)

AVATAR = "https://cdn.discordapp.com/avatars/1/abc.png?size=1024"
DAY = date(2026, 12, 7)
PNG = b"\x89PNG\r\n\x1a\n fake"


def _member(mid, name, avatar=None, departed=False, group_year=2024):
    return {
        "id": mid,
        "display_name": name,
        "username": name.lower(),
        "avatar_url": avatar,
        "departed": departed,
        "lurker": False,
        "group_year": group_year,
    }


# ---- Avatars -----------------------------------------------------------------


def test_avatar_fetch_url_asks_discord_cdn_for_128px():
    url = avatar_fetch_url(AVATAR)
    parts = urlsplit(url)
    assert parts.hostname == "cdn.discordapp.com"
    assert parse_qs(parts.query) == {"size": ["128"]}


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "http://cdn.discordapp.com/avatars/1/abc.png",  # not HTTPS
        "https://example.com/avatar.png",
        "https://cdn.discordapp.com.evil.example/a.png",
        "https://cdn.discordapp.com:8443/avatars/1/abc.png",
        "https://cdn.discordapp.com:0/avatars/1/abc.png",  # falsy port
        "https://x:y@cdn.discordapp.com/a.png",  # userinfo
        "https://evil.example\\@cdn.discordapp.com/a.png",  # parser differential
        "file:///etc/passwd",
        "https://[not-a-host/a.png",
    ],
)
def test_avatar_fetch_url_rejects_other_hosts(url):
    """Only Discord's CDN is fetched, so a stored URL can't make the server
    request arbitrary hosts."""
    assert avatar_fetch_url(url) is None


def _transport(handler):
    requested = []

    def wrapped(request):
        requested.append(str(request.url))
        return handler(request)

    return httpx.MockTransport(wrapped), requested


@pytest.mark.asyncio
async def test_fetch_avatars_embeds_images_as_data_uris():
    transport, requested = _transport(
        lambda r: httpx.Response(
            200, content=PNG, headers={"content-type": "image/png"}
        )
    )
    result = await fetch_avatars([AVATAR, AVATAR, None], transport=transport)
    assert result == {AVATAR: "data:image/png;base64," + base64.b64encode(PNG).decode()}
    assert len(requested) == 1  # duplicates fetched once
    assert "size=128" in requested[0]


@pytest.mark.asyncio
async def test_fetch_avatars_never_requests_other_hosts():
    transport, requested = _transport(lambda r: httpx.Response(200))
    result = await fetch_avatars(["https://example.com/a.png"], transport=transport)
    assert result == {}
    assert requested == []


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, content=PNG, headers={"content-type": "image/png"}),
        httpx.Response(
            200, content=b"<svg/>", headers={"content-type": "image/svg+xml"}
        ),
        httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"}),
        httpx.Response(
            200,
            content=b"x" * (AVATAR_MAX_BYTES + 1),
            headers={"content-type": "image/png"},
        ),
    ],
    ids=["not-found", "svg", "html", "too-big"],
)
@pytest.mark.asyncio
async def test_fetch_avatars_skips_bad_responses(response):
    """Failures fall back to the Member's initial instead of breaking the PDF."""
    transport, _ = _transport(lambda r: response)
    assert await fetch_avatars([AVATAR], transport=transport) == {}


@pytest.mark.asyncio
async def test_fetch_avatars_gives_up_on_slow_downloads():
    """A whole-download limit, not just per read, so slow drips can't stall."""

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.02)
                yield b"x"

    transport, _ = _transport(
        lambda r: httpx.Response(
            200, stream=SlowStream(), headers={"content-type": "image/png"}
        )
    )
    with patch("dashboard.pdf_export.AVATAR_TOTAL_TIMEOUT", 0.1):
        assert await fetch_avatars([AVATAR], transport=transport) == {}


@pytest.mark.asyncio
async def test_fetch_avatars_survives_network_errors():
    def boom(request):
        raise httpx.ConnectError("offline", request=request)

    transport, _ = _transport(boom)
    assert await fetch_avatars([AVATAR], transport=transport) == {}


# ---- Context builders ----------------------------------------------------------


def test_tier_list_context_keeps_tier_and_rank_order():
    members = [
        _member("1", "Ann", AVATAR),
        _member("2", "Bob", departed=True),
        _member("3", "Cat"),
    ]
    tier_list = {
        "id": 5,
        "name": "Funniest",
        "tiers": {
            "S": ["3", "1"],
            "A": [],
            "B": ["2", "999"],
            "C": [],
            "D": [],
            "E": [],
            "F": [],
        },
    }
    ctx = tier_list_pdf_context(tier_list, members, {AVATAR: "data:x"}, DAY)
    assert [t["tier"] for t in ctx["tiers"]] == ["S", "A", "B", "C", "D", "E", "F"]
    assert [m["name"] for m in ctx["tiers"][0]["members"]] == ["Cat", "Ann"]
    assert ctx["tiers"][0]["members"][1]["avatar"] == "data:x"
    assert ctx["tiers"][0]["members"][0]["avatar"] is None
    # Unknown IDs (e.g. a bot) are skipped, like on the page.
    assert [m["name"] for m in ctx["tiers"][2]["members"]] == ["Bob"]
    assert ctx["tiers"][2]["members"][0]["departed"] is True
    assert ctx["ranked"] == 3
    assert ctx["subtitle"] == "Funniest"
    assert ctx["exported"] == "Exported Dec 7, 2026"
    assert tier_list_avatar_urls(tier_list, members) == [AVATAR]


def _timeline():
    return {
        "years": [2022, 2023, 2024],
        "members": [
            _member("1", "zed", AVATAR, group_year=2022),
            _member("2", "Amy", group_year=2024),
            _member("3", "Bea", group_year=2024),
        ],
        "statuses": [
            {"member_id": "1", "year": 2024, "status": "active", "note": None},
            {"member_id": "2", "year": 2024, "status": "active", "note": "Ran events"},
            {"member_id": "3", "year": 2024, "status": "not_relevant", "note": None},
            {"member_id": "1", "year": 2022, "status": "inactive", "note": ""},
            {"member_id": "999", "year": 2023, "status": "active", "note": None},
        ],
        "message_counts": {"1": {"2024": 1, "2022": 40}, "2": {"2024": 1234}},
    }


def test_timeline_context_only_years_with_year_statuses():
    ctx = timeline_pdf_context(_timeline(), {}, DAY)
    # 2023 only has an unknown Member, so it's left out; oldest first.
    assert [y["year"] for y in ctx["years"]] == [2022, 2024]
    y2024 = ctx["years"][1]
    assert y2024["joined"] == 2
    assert [z["status"] for z in y2024["zones"]] == [
        "active",
        "inactive",
        "not_relevant",
    ]
    assert [z["label"] for z in y2024["zones"]] == [
        "Active",
        "Inactive",
        "Not Relevant",
    ]
    active = y2024["zones"][0]["members"]
    assert [m["name"] for m in active] == ["Amy", "zed"]  # case-insensitive sort
    assert active[0]["note"] == "Ran events" and active[0]["messages"] == 1234
    assert active[1]["note"] == "" and active[1]["messages"] == 1
    assert y2024["zones"][1]["members"] == []
    assert ctx["years"][0]["zones"][1]["members"][0]["messages"] == 40
    assert timeline_avatar_urls(_timeline()) == [AVATAR]


# ---- File names ------------------------------------------------------------------


def test_export_filename_strips_unsafe_characters():
    assert (
        export_filename("Tier List", 'Best/Worst: "ever"?', "2026-12-07")
        == "Tier List - Best-Worst- -ever - 2026-12-07.pdf"
    )
    assert export_filename("Member Timeline", "", "2026-12-07") == (
        "Member Timeline - 2026-12-07.pdf"
    )


def test_export_filename_extension_defaults_to_pdf_and_can_be_png():
    assert export_filename("Tier List", "x").endswith(".pdf")
    assert export_filename("Tier List", "x", ext="png") == "Tier List - x.png"


def test_content_disposition_carries_unicode_names():
    header = content_disposition("Tier List - 🐙 古 - 2026-12-07.pdf")
    assert header.startswith('attachment; filename="Tier List - _ _ - 2026-12-07.pdf"')
    assert "filename*=UTF-8''Tier%20List%20-%20%F0%9F%90%99%20%E5%8F%A4" in header


# ---- Templates -------------------------------------------------------------------


def test_pdf_templates_escape_names_and_notes():
    """Names and notes are user-controlled: they must be escaped in the HTML."""
    timeline = _timeline()
    timeline["members"][1]["display_name"] = "<script>x</script>"
    timeline["statuses"][1]["note"] = "<img src=x onerror=alert(1)>"
    html = templates.env.get_template("pdf/member_timeline.html").render(
        **timeline_pdf_context(timeline, {}, DAY)
    )
    assert "<script>x" not in html and "&lt;script&gt;x" in html
    assert "<img src=x" not in html
    assert "1,234 msgs" in html


# ---- Routes ----------------------------------------------------------------------


def _session(stack):
    factory = stack.enter_context(patch("dashboard.app.async_session"))
    session = AsyncMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    return session


async def _get(path):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


def _tier_list_patches(stack, tier_list, render_name="render_pdf", result=None):
    _session(stack)
    stack.enter_context(
        patch("dashboard.app.get_tier_list", AsyncMock(return_value=tier_list))
    )
    stack.enter_context(
        patch(
            "dashboard.app.get_sidebar_members",
            AsyncMock(return_value=[_member("1", "Ann", AVATAR)]),
        )
    )
    stack.enter_context(
        patch("dashboard.app.fetch_avatars", AsyncMock(return_value={}))
    )
    stack.enter_context(patch("dashboard.app.export_date", MagicMock(return_value=DAY)))
    return stack.enter_context(
        patch(
            f"dashboard.app.{render_name}",
            MagicMock(return_value=result or b"%PDF-1.7 fake"),
        )
    )


@pytest.mark.asyncio
async def test_tier_list_export_downloads_a_pdf():
    tier_list = {"id": 5, "name": "Funniest 🐙", "tiers": {"S": ["1"]}}
    with ExitStack() as stack:
        render = _tier_list_patches(stack, tier_list)
        response = await _get("/tier-list/5/export.pdf")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content == b"%PDF-1.7 fake"
    assert response.headers["cache-control"] == "no-store"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="Tier List - Funniest _ - ')
    assert "%F0%9F%90%99%20-%202026-12-07.pdf" in disposition
    html = render.call_args.args[0]
    assert "Funniest 🐙" in html and "Ann" in html


@pytest.mark.asyncio
async def test_tier_list_export_404_for_unknown_list():
    with ExitStack() as stack:
        render = _tier_list_patches(stack, None)
        response = await _get("/tier-list/5/export.pdf")
    assert response.status_code == 404
    render.assert_not_called()


@pytest.mark.asyncio
async def test_tier_list_export_rejects_out_of_range_id():
    response = await _get(f"/tier-list/{2**31}/export.pdf")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_export_503_when_weasyprint_is_unavailable():
    with ExitStack() as stack:
        render = _tier_list_patches(stack, {"id": 5, "name": "x", "tiers": {}})
        render.side_effect = ExportUnavailableError("no pango")
        response = await _get("/tier-list/5/export.pdf")
    assert response.status_code == 503
    assert response.json()["detail"] == "Export isn’t available on this server"


@pytest.mark.asyncio
async def test_timeline_export_downloads_a_pdf():
    with ExitStack() as stack:
        _session(stack)
        stack.enter_context(
            patch(
                "dashboard.app.get_member_timeline", AsyncMock(return_value=_timeline())
            )
        )
        fetch = stack.enter_context(
            patch("dashboard.app.fetch_avatars", AsyncMock(return_value={}))
        )
        stack.enter_context(
            patch("dashboard.app.export_date", MagicMock(return_value=DAY))
        )
        render = stack.enter_context(
            patch("dashboard.app.render_pdf", MagicMock(return_value=b"%PDF-1.7 fake"))
        )
        response = await _get("/members/export.pdf")
    assert response.status_code == 200
    assert (
        'filename="Member Timeline - 2026-12-07.pdf"'
        in (response.headers["content-disposition"])
    )
    assert fetch.await_args.args[0] == [AVATAR]  # only placed Members' avatars
    html = render.call_args.args[0]
    assert "Ran events" in html and "Not Relevant" in html


FAKE_PNG = b"\x89PNG fake"


@pytest.mark.asyncio
async def test_tier_list_export_downloads_a_png():
    tier_list = {"id": 5, "name": "Funniest", "tiers": {"S": ["1"]}}
    with ExitStack() as stack:
        render = _tier_list_patches(stack, tier_list, "render_png", FAKE_PNG)
        response = await _get("/tier-list/5/export.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == FAKE_PNG
    assert response.headers["cache-control"] == "no-store"
    disposition = response.headers["content-disposition"]
    assert disposition.split(";")[1].strip().endswith('.png"')
    assert disposition.endswith(".png")
    html = render.call_args.args[0]
    assert f'id="{IMAGE_END_ANCHOR}"' in html
    assert "counter(pages)" not in html


@pytest.mark.asyncio
async def test_tier_list_pdf_export_keeps_page_footer_and_no_end_anchor():
    tier_list = {"id": 5, "name": "Funniest", "tiers": {"S": ["1"]}}
    with ExitStack() as stack:
        render = _tier_list_patches(stack, tier_list)
        await _get("/tier-list/5/export.pdf")
    html = render.call_args.args[0]
    assert "counter(pages)" in html
    assert IMAGE_END_ANCHOR not in html


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/tier-list/5/export.gif", "/members/export.gif"])
async def test_export_rejects_unknown_format(path):
    response = await _get(path)
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_png_export_503_when_unavailable():
    with ExitStack() as stack:
        render = _tier_list_patches(
            stack, {"id": 5, "name": "x", "tiers": {}}, "render_png"
        )
        render.side_effect = ExportUnavailableError("no pypdfium2")
        response = await _get("/tier-list/5/export.png")
    assert response.status_code == 503
    assert response.json()["detail"] == "Export isn’t available on this server"


@pytest.mark.asyncio
async def test_tier_list_png_export_404_for_unknown_list():
    with ExitStack() as stack:
        render = _tier_list_patches(stack, None, "render_png")
        response = await _get("/tier-list/5/export.png")
    assert response.status_code == 404
    render.assert_not_called()


@pytest.mark.asyncio
async def test_timeline_export_downloads_a_png():
    with ExitStack() as stack:
        _session(stack)
        stack.enter_context(
            patch(
                "dashboard.app.get_member_timeline", AsyncMock(return_value=_timeline())
            )
        )
        stack.enter_context(
            patch("dashboard.app.fetch_avatars", AsyncMock(return_value={}))
        )
        stack.enter_context(
            patch("dashboard.app.export_date", MagicMock(return_value=DAY))
        )
        render = stack.enter_context(
            patch("dashboard.app.render_png", MagicMock(return_value=FAKE_PNG))
        )
        response = await _get("/members/export.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "no-store"
    disposition = response.headers["content-disposition"]
    assert 'filename="Member Timeline - 2026-12-07.png"' in disposition
    assert disposition.endswith(".png")
    html = render.call_args.args[0]
    assert f'id="{IMAGE_END_ANCHOR}"' in html
    assert "counter(pages)" not in html


# ---- rasterize_pdf (pypdfium2 + Pillow only; no Pango needed) ------------------------


def _blank_pdf(*heights_pt, width_pt=612):
    doc = pdfium.PdfDocument.new()
    for h in heights_pt:
        doc.new_page(width_pt, h)
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def _size(png):
    image = Image.open(io.BytesIO(png))
    assert image.format == "PNG"
    return image.size


def test_rasterize_pdf_stacks_pages_into_one_png():
    width, height = _size(rasterize_pdf(_blank_pdf(800, 800)))
    assert abs(width - 1632) <= 2  # 612pt * 2 / 0.75
    assert abs(height - 4268) <= 2  # 1600pt * 2 / 0.75


def test_rasterize_pdf_crops_the_last_page():
    width, height = _size(rasterize_pdf(_blank_pdf(800, 800), last_page_height_px=100))
    assert abs(width - 1632) <= 2
    assert abs(height - (2133 + 200)) <= 2


RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 160, 0), (0, 0, 255), (255, 255, 255)


def _marked_pdf(*pages):
    """A PDF of 612pt-wide pages; each is (height_pt, [(top_pt, bottom_pt, rgb)])."""
    images = []
    for height, bands in pages:
        image = Image.new("RGB", (612, height), WHITE)
        draw = ImageDraw.Draw(image)
        for top, bottom, colour in bands:
            draw.rectangle((0, top, 611, bottom - 1), fill=colour)
        images.append(image)
    buf = io.BytesIO()
    # 72 dpi: one image pixel is one PDF point.
    images[0].save(buf, "PDF", resolution=72, save_all=True, append_images=images[1:])
    return buf.getvalue()


def _pixels(png):
    return Image.open(io.BytesIO(png)).convert("RGB")


def _close(colour, expected, tolerance=8):
    return all(abs(a - b) <= tolerance for a, b in zip(colour, expected, strict=True))


def test_rasterize_pdf_keeps_the_top_and_cuts_the_bottom():
    # Page 1: red band at the top. Page 2: green at 300-350pt, blue at the bottom.
    pdf = _marked_pdf(
        (800, [(0, 50, RED)]), (800, [(300, 350, GREEN), (750, 800, BLUE)])
    )
    # Keep 600 CSS px (450pt) of page 2: the green band stays, the blue goes.
    image = _pixels(rasterize_pdf(pdf, last_page_height_px=600))
    px_per_pt = IMAGE_SCALE / 0.75
    page = round(800 * px_per_pt)
    assert abs(image.height - (page + round(450 * px_per_pt))) <= 2
    assert _close(image.getpixel((10, 5)), RED)  # page 1 starts at the top
    assert _close(image.getpixel((10, page + round(325 * px_per_pt))), GREEN)
    assert _close(image.getpixel((10, image.height - 3)), WHITE)  # blue cut off
    assert not any(
        _close(image.getpixel((10, y)), BLUE) for y in range(page, image.height, 7)
    )


def test_rasterize_pdf_trim_cuts_blank_space_below_the_content():
    pdf = _marked_pdf((800, [(0, 50, RED), (100, 200, GREEN)]))
    image = _pixels(rasterize_pdf(pdf, trim=True))
    px_per_pt = IMAGE_SCALE / 0.75
    padding = round(IMAGE_PADDING_PX * IMAGE_SCALE)
    # Content ends at 200pt; the trim keeps IMAGE_PADDING_PX CSS px below it.
    assert abs(image.height - (round(200 * px_per_pt) + padding)) <= 3
    assert _close(image.getpixel((10, round(150 * px_per_pt))), GREEN)
    assert _close(image.getpixel((10, image.height - 1)), WHITE)


def test_rasterize_pdf_trim_leaves_a_blank_page_whole():
    pdf = _marked_pdf((800, []))
    assert abs(_pixels(rasterize_pdf(pdf, trim=True)).height - 2133) <= 2


def test_render_png_trims_when_the_end_marker_is_missing(caplog):
    pdf = _marked_pdf((800, [(0, 100, RED)]))
    document = MagicMock()
    document.pages = [MagicMock(anchors={})]
    document.write_pdf.return_value = pdf
    with patch.object(pdf_export, "_weasyprint_document", return_value=document):
        png = render_png("<html></html>")
    assert "no #export-end marker" in caplog.text
    # Not the whole 800pt page: trimmed to the red band plus padding.
    assert _pixels(png).height < round(800 * IMAGE_SCALE / 0.75) / 2


def test_rasterize_pdf_does_not_crop_when_height_exceeds_page():
    pdf = _blank_pdf(800, 800)
    _, full = _size(rasterize_pdf(pdf))
    _, tall = _size(rasterize_pdf(pdf, last_page_height_px=100_000))
    assert abs(full - tall) <= 2


def test_rasterize_pdf_shrinks_to_max_pixels(monkeypatch):
    monkeypatch.setattr(pdf_export, "IMAGE_MAX_PIXELS", 200_000)
    width, height = _size(rasterize_pdf(_blank_pdf(800, 800)))
    assert width > 0 and height > 0
    assert width * height <= 200_000 * 1.02


def test_rasterize_pdf_raises_when_pypdfium2_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "pypdfium2", None)
    with pytest.raises(ExportUnavailableError):
        rasterize_pdf(b"%PDF")


# ---- Real rendering (needs Pango; runs in the Docker image) ------------------------


def _weasyprint_loads():
    try:
        import weasyprint  # noqa: F401
    except (ImportError, OSError):
        return False
    return True


@pytest.mark.skipif(not _weasyprint_loads(), reason="WeasyPrint/Pango not installed")
def test_render_pdf_produces_a_pdf_and_fetches_nothing():
    timeline = _timeline()
    # A non-data URL must not be fetched; the image is simply dropped.
    html = templates.env.get_template("pdf/member_timeline.html").render(
        **timeline_pdf_context(timeline, {AVATAR: "https://example.com/x.png"}, DAY)
    )
    with patch("urllib.request.OpenerDirector.open") as opened:
        pdf = render_pdf(html)
    assert pdf.startswith(b"%PDF")
    opened.assert_not_called()


@pytest.mark.skipif(not _weasyprint_loads(), reason="WeasyPrint/Pango not installed")
def test_render_png_produces_a_cropped_png_and_fetches_nothing():
    timeline = _timeline()
    context = timeline_pdf_context(
        timeline, {AVATAR: "https://example.com/x.png"}, DAY
    ) | {
        "image": True,
        "image_padding": IMAGE_PADDING_PX,
        "image_end_anchor": IMAGE_END_ANCHOR,
    }
    html = templates.env.get_template("pdf/member_timeline.html").render(**context)
    with patch("urllib.request.OpenerDirector.open") as opened:
        png = render_png(html)
    opened.assert_not_called()
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = _size(png)
    assert abs(width - round(816 * IMAGE_SCALE)) <= 2
    assert 0 < height < 19200 * IMAGE_SCALE / 4  # cropped, not a full 200in page
    # The crop lands just below the content: the bottom padding is blank, and
    # the last card ends within a little more than that above the bottom.
    image = _pixels(png)
    padding = round(IMAGE_PADDING_PX * IMAGE_SCALE)
    rows = [
        any(image.getpixel((x, y)) != WHITE for x in range(0, width, 4))
        for y in range(height)
    ]
    blank_below = rows[::-1].index(True)
    assert padding - 4 <= blank_below <= padding + round(24 * IMAGE_SCALE)


# ---- Export limits ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_export_answers_503_when_too_many_are_in_flight(monkeypatch):
    monkeypatch.setattr(app_module._EXPORTS, "in_flight", 6)
    with ExitStack() as stack:
        render = _tier_list_patches(stack, {"id": 5, "name": "Funniest", "tiers": {}})
        response = await _get("/tier-list/5/export.png")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
    render.assert_not_called()


@pytest.mark.asyncio
async def test_export_frees_its_request_slot_afterwards():
    before = app_module._EXPORTS.in_flight
    with ExitStack() as stack:
        _tier_list_patches(stack, None)  # 404 path: the slot is still released
        response = await _get("/tier-list/5/export.pdf")
    assert response.status_code == 404
    assert app_module._EXPORTS.in_flight == before


@pytest.mark.asyncio
async def test_limiter_request_slots_are_bounded():
    limiter = _ExportLimiter(max_renders=1, max_requests=1)
    with limiter.request():
        with pytest.raises(Exception) as exc:
            with limiter.request():
                pass
        assert exc.value.status_code == 503
    with limiter.request():  # freed again
        assert limiter.in_flight == 1


@pytest.mark.asyncio
async def test_limiter_keeps_the_render_slot_until_the_thread_finishes():
    limiter = _ExportLimiter(max_renders=1, max_requests=10)
    release = threading.Event()
    started = threading.Event()

    def slow():
        started.set()
        release.wait(5)
        return "slow"

    first = asyncio.ensure_future(limiter.run(slow))
    await asyncio.to_thread(started.wait, 5)
    first.cancel()  # the client went away; the thread is still rendering
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.ensure_future(limiter.run(lambda: "fast"))
    await asyncio.sleep(0.2)
    assert not second.done()  # still waiting for the slow render's slot
    release.set()
    assert await asyncio.wait_for(second, 5) == "fast"


@pytest.mark.asyncio
async def test_limiter_releases_the_slot_when_the_render_fails():
    limiter = _ExportLimiter(max_renders=1, max_requests=10)

    def boom():
        raise ExportUnavailableError("no pango")

    with pytest.raises(ExportUnavailableError):
        await limiter.run(boom)
    assert await asyncio.wait_for(limiter.run(lambda: "ok"), 5) == "ok"
