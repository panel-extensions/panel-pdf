import json
import os
import re
import subprocess
import sys
from io import BytesIO
from urllib.parse import urlsplit

import panel as pn
import pytest
from panel.tests.util import serve_component, wait_until
from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas
from tornado.iostream import StreamClosedError
from tornado.web import RequestHandler

from panel_pdf import PDFViewer


@pytest.fixture(autouse=True)
def offline(page):
    external = []
    errors = []

    def local_only(route):
        url = urlsplit(route.request.url)
        if url.scheme in ("http", "https") and url.hostname != "127.0.0.1":
            external.append(url.hostname)
            route.abort()
        else:
            route.continue_()

    page.context.route("**/*", local_only)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        yield
    finally:
        pn.state.reset()
    assert not external
    assert not errors


def survey(count=3, padding=0):
    data = BytesIO()
    canvas = Canvas(data, pagesize=(480, 520), invariant=True, pageCompression=0)
    for number in range(1, count + 1):
        canvas.bookmarkPage(str(number))
        canvas.setFillColorRGB(0.06, 0.21, 0.36)
        canvas.setFont("Helvetica-Bold", 12)
        canvas.drawString(40, 470, f"ESTUARY SURVEY     /     SITE {number:02}")
        canvas.setFont("Helvetica-Bold", 26)
        canvas.drawString(40, 416, "Waterbird counts")
        canvas.setFont("Helvetica", 14)
        canvas.drawString(40, 383, "Birds recorded by habitat during the spring census")
        for i, habitat in enumerate(["Marsh", "Lagoon", "Inlet", "Sandbar"]):
            y = 320 - i * 50
            canvas.drawString(40, y, habitat)
            value = (number * 31 + i * 72) % 204 + 65
            canvas.setFillColorRGB(0.05, 0.48, 0.5)
            canvas.rect(122, y - 4, value, 18, fill=1, stroke=0)
            canvas.setFillColorRGB(0.06, 0.21, 0.36)
            canvas.drawString(132 + value, y, str(value))
        canvas.drawString(40, 56, "Go to middle site")
        canvas.linkRect("Middle", str(count // 2 + 1), [38, 50, 165, 74], relative=0)
        canvas.addLiteral("%" + "x" * padding)
        canvas.showPage()
    canvas.save()
    return data.getvalue()


@pytest.fixture(scope="module")
def long_pdf():
    return survey(48, 72_000)


def serve_ranges(page, data, *, status=206):
    transfers = []
    etag = '"survey-v1"'

    class Report(RequestHandler):
        def get(self):
            start, end = map(int, self.request.headers["Range"].removeprefix("bytes=").split("-"))
            chunk = data[start : end + 1]
            self.set_header("ETag", etag)
            self.set_status(status)
            if status == 206:
                self.set_header("Content-Range", f"bytes {start}-{start + len(chunk) - 1}/{len(data)}")
            elif status == 200:
                chunk = data
            else:
                chunk = b""
            self.set_header("Content-Type", "application/pdf")
            self.finish(chunk)
            transfers.append((start, len(chunk)))

    viewer = PDFViewer(object="/lab/report.pdf", width=820, height=680)
    serve_component(page, viewer, prefix="/lab", suffix="/lab/", extra_patterns=[(r"/report\.pdf", Report)])

    def change_response(code, tag=etag):
        nonlocal status, etag
        status, etag = code, tag

    return transfers, change_response


def test_partial_load_and_internal_destination(page, long_pdf):
    """Navigation must fetch new bytes without downloading every page on first paint."""
    transfers, _ = serve_ranges(page, long_pdf)
    layer = page.locator(".textLayer")
    expect(layer).to_contain_text("SITE 01")
    assert "/lab/static/extensions/panel-pdf/" in page.workers[0].url
    first = sum(size for _, size in transfers)
    assert 0 < first < len(long_pdf) // 4
    page.get_by_role("button", name="Go to document destination").click()
    expect(layer).to_contain_text("SITE 25")
    assert first < sum(size for _, size in transfers) < len(long_pdf) // 2
    assert max(size for _, size in transfers) <= 65536


@pytest.mark.parametrize("code", [403, 416, 206, 200])
def test_unavailable_or_replaced_document(page, long_pdf, code):
    """Reject both a changed ETag on a range and a full response to an If-Range mismatch."""
    transfers, change_response = serve_ranges(page, long_pdf)
    expect(page.locator(".textLayer")).to_contain_text("SITE 01")
    change_response(code, '"survey-v2"')
    with page.expect_request("**/report.pdf") as request:
        page.get_by_role("button", name="Go to document destination").click()
    assert request.value.headers["if-range"] == '"survey-v1"'
    expect(page.get_by_text("Could not open PDF")).to_be_visible()
    expect(page.locator(".pdf-reader canvas, .textLayer")).to_have_count(0)
    wait_until(lambda: not page.workers, page)
    requests = len(transfers)
    change_response(206)
    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden', { value: true, configurable: true })
        document.dispatchEvent(new Event('visibilitychange'))
        delete document.hidden
        document.dispatchEvent(new Event('visibilitychange'))
    }""")
    expect(page.get_by_text("Could not open PDF")).to_be_visible()
    assert len(transfers) == requests


def test_full_response_fallback(page):
    data = survey()
    transfers, _ = serve_ranges(page, data, status=200)
    expect(page.locator(".textLayer")).to_contain_text("SITE 01")
    page.get_by_role("button", name="Next page").click()
    expect(page.locator(".textLayer")).to_contain_text("SITE 02")
    assert transfers == [(0, len(data))]


@pytest.mark.parametrize("declared", [False, True])
def test_full_response_size_limit(page, declared):
    """Stop reading a full response from a server without range support at 128 MiB."""
    state = {"closed": False, "completed": False}

    class Unbounded(RequestHandler):
        async def get(self):
            self.set_header("Content-Type", "application/pdf")
            padding = b" " * 2**20
            if declared:
                self.set_header("Content-Length", str(len(survey()) + 256 * len(padding)))
            try:
                self.write(survey())
                for _ in range(256):
                    self.write(padding)
                    await self.flush()
                await self.finish()
            except StreamClosedError:
                state["closed"] = True
            else:
                state["completed"] = True

    viewer = PDFViewer(object="/lab/large.pdf", width=480)
    serve_component(page, viewer, prefix="/lab", suffix="/lab/", extra_patterns=[(r"/large\.pdf", Unbounded)])
    expect(page.get_by_text("Could not open PDF")).to_be_visible(timeout=30000)
    wait_until(lambda: state["closed"], page)
    assert not state["completed"]


def test_thumbnail_rail_renders_nearby_pages_only(page):
    data = BytesIO()
    canvas = Canvas(data, pagesize=(200, 200), invariant=True)
    for number in range(1, 5001):
        canvas.drawString(20, 100, f"PAGE {number:04}")
        canvas.showPage()
    canvas.save()
    viewer = PDFViewer(object=data.getvalue(), width=480)
    jump = pn.ui.Button(label="Go to 2500")
    jump.on_click(lambda _: setattr(viewer, "page", 2500))
    serve_component(page, pn.ui.Column(jump, viewer))
    reader = page.locator(".pdf-reader")
    layer = reader.locator(".textLayer")
    expect(layer).to_contain_text("PAGE 0001")
    reader.get_by_role("button", name="Thumbnails").click()
    rail = reader.locator("aside")
    expect(rail.get_by_role("button", name="Show page 1", exact=True).locator("canvas")).to_be_visible()
    assert rail.locator("button").count() <= 20
    # Moving the rendered range keeps mounted thumbnails, and keyboard focus, in place.
    focused = rail.get_by_role("button", name="Show page 2", exact=True)
    focused.focus()
    shown = rail.locator("button").count()
    rail.evaluate("rail => rail.scrollBy(0, 156)")
    expect(rail.get_by_role("button", name=f"Show page {shown + 1}", exact=True)).to_be_attached()
    expect(focused).to_be_focused()
    rail.hover()
    page.mouse.wheel(0, 5000 * 156)
    last = rail.get_by_role("button", name="Show page 5000")
    expect(last.locator("canvas")).to_be_visible()
    assert rail.locator("button").count() <= 20
    last.click()
    expect(layer).to_contain_text("PAGE 5000")
    expect(last).to_have_attribute("aria-current", "page")
    page.get_by_role("button", name="Go to 2500").click()
    middle = rail.get_by_role("button", name="Show page 2500", exact=True)
    expect(middle).to_have_attribute("aria-current", "page")
    expect(middle).to_be_in_viewport()
    expect(rail.locator("[aria-current]")).to_have_count(1)
    assert rail.locator("button").count() <= 20


def test_dark_search_and_lazy_thumbnails(page, long_pdf, output_path):
    page.emulate_media(color_scheme="dark")
    serve_ranges(page, long_pdf)
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")
    expect(reader.locator("nav")).to_have_css("background-color", "rgb(32, 42, 57)")
    expect(reader.locator("nav")).to_have_css("color", "rgb(237, 244, 255)")
    expect(reader.locator(".pdf-page")).to_have_css("background-color", "rgb(255, 255, 255)")
    expect(reader.locator("aside canvas")).to_have_count(0)
    reader.get_by_role("button", name="Thumbnails").click()
    first = reader.get_by_role("button", name="Show page 1", exact=True)
    expect(first.locator("canvas")).to_be_visible()
    assert reader.locator("aside canvas").count() <= 5
    reader.locator("aside").hover()
    page.mouse.wheel(0, 24 * 156)
    middle = reader.get_by_role("button", name="Show page 25")
    middle.scroll_into_view_if_needed()
    expect(middle.locator("canvas")).to_be_visible()
    expect(first.locator("canvas")).to_have_count(0)
    middle.click()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 25")
    reader.get_by_role("button", name="Find in PDF").click()
    query = reader.get_by_role("searchbox")
    query.fill("Lagoon")
    expect(reader.locator(".pdf-find output")).to_have_text("25/48", timeout=15000)
    expect(reader.locator(".highlight.selected")).to_have_text("Lagoon")
    reader.get_by_role("button", name="Next match").click()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 26")
    reader.get_by_role("button", name="Previous match").click()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 25")
    expect(reader.locator(".highlight.selected")).to_be_visible()
    reader.screenshot(path=f"{output_path}/dark-search.png")
    query.fill("")
    expect(reader.locator(".highlight")).to_have_count(0)
    expect(query).to_be_hidden()
    expect(reader.get_by_role("button", name="Find in PDF")).to_have_attribute("aria-expanded", "false")


def test_dark_config_and_host_theme_changes(page):
    """A live host theme can override the initial Panel theme, independent of OS preference."""
    page.emulate_media(color_scheme="light")
    with pn.config.set(theme="dark"):
        serve_component(page, PDFViewer(object=survey(), width=480))
    nav = page.locator(".pdf-reader nav")
    expect(nav).to_have_css("background-color", "rgb(32, 42, 57)")
    page.evaluate("document.documentElement.dataset.theme = 'light'")
    expect(nav).to_have_css("background-color", "rgb(255, 255, 255)")
    page.evaluate("document.body.dataset.jpThemeLight = 'false'")
    expect(nav).to_have_css("background-color", "rgb(32, 42, 57)")
    page.evaluate("document.body.dataset.vscodeThemeKind = 'vscode-light'")
    expect(nav).to_have_css("background-color", "rgb(255, 255, 255)")


@pytest.mark.parametrize("in_page", [True, False])
def test_theme_toggle(page, in_page):
    viewer = PDFViewer(object=survey(), width=480)
    if in_page:
        app = pn.ui.Page(main=[viewer], dark_theme=False, theme_toggle=True)
    else:
        app = pn.ui.Column(pn.ui.ThemeToggle(value=False), viewer)
    serve_component(page, app)
    nav = page.locator(".pdf-reader nav")
    expect(nav).to_have_css("background-color", "rgb(255, 255, 255)")
    page.get_by_role("button", name="Toggle theme").click()
    expect(nav).to_have_css("background-color", "rgb(18, 18, 18)")
    expect(page.locator(".pdf-page")).to_have_css("background-color", "rgb(255, 255, 255)")


def test_offscreen_navigation_starts_disabled(page):
    viewer = PDFViewer(object=survey(), width=480, margin=(1500, 0, 0, 0))
    serve_component(page, viewer)
    reader = page.locator(".pdf-reader")
    expect(reader).not_to_be_in_viewport()
    expect(reader.locator("nav button:enabled")).to_have_count(0)
    reader.scroll_into_view_if_needed()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")
    expect(reader.get_by_role("button", name="Previous page")).to_be_disabled()
    expect(reader.get_by_role("button", name="Next page")).to_be_enabled()


def test_search_scrolls_to_match_on_new_page(page):
    serve_component(page, PDFViewer(object=survey(), width=600, height=240))
    expect(page.locator(".textLayer")).to_contain_text("SITE 01")
    page.get_by_role("button", name="Find in PDF").click()
    query = page.get_by_role("searchbox")
    query.fill("Sandbar")
    marker = page.locator(".highlight.selected")
    expect(marker).to_be_in_viewport()
    query.press("Enter")
    expect(page.locator(".textLayer")).to_contain_text("SITE 02")
    expect(marker).to_be_in_viewport()


def _assert_single_row_toolbar(reader):
    metrics = reader.evaluate("""reader => {
        const nav = reader.querySelector('nav')
        const box = nav.getBoundingClientRect()
        const readerBox = reader.getBoundingClientRect()
        const inFlow = [...nav.querySelectorAll('button, input, output, small')].filter(el => {
            if (el.hidden) return false
            const style = getComputedStyle(el)
            if (style.display === 'none' || style.position === 'absolute') return false
            const zoomGroup = el.closest('.pdf-zoom-controls')
            if (zoomGroup && getComputedStyle(zoomGroup).position === 'absolute') return false
            const rect = el.getBoundingClientRect()
            return rect.width > 0 && rect.height > 0
        })
        const rects = inFlow.map(el => {
            const rect = el.getBoundingClientRect()
            return {
                label: el.getAttribute('aria-label') || el.tagName,
                left: rect.left,
                right: rect.right,
                top: rect.top,
                bottom: rect.bottom,
                center: rect.top + rect.height / 2,
            }
        }).sort((a, b) => a.left - b.left)
        let maxOverlap = 0
        for (let i = 1; i < rects.length; i++) {
            maxOverlap = Math.max(maxOverlap, rects[i - 1].right - rects[i].left)
        }
        const centers = rects.map(r => r.center)
        const standalone = nav.querySelector('small')
        let standaloneBox = null
        if (standalone && !standalone.hidden) {
            const style = getComputedStyle(standalone)
            const r = standalone.getBoundingClientRect()
            standaloneBox = {
                position: style.position,
                left: r.left,
                right: r.right,
                top: r.top,
                bottom: r.bottom,
            }
        }
        const find = nav.querySelector('.pdf-find')
        const findBox = find.getBoundingClientRect()
        const findChildrenRight = [...find.children]
            .filter(el => !el.hidden && getComputedStyle(el).display !== 'none')
            .map(el => el.getBoundingClientRect().right)
        return {
            height: box.height,
            scrollWidth: nav.scrollWidth,
            clientWidth: nav.clientWidth,
            findScrollWidth: find.scrollWidth,
            findClientWidth: find.clientWidth,
            findRight: findBox.right,
            findChildrenMaxRight: findChildrenRight.length ? Math.max(...findChildrenRight) : findBox.right,
            maxCenterDelta: Math.max(...centers) - Math.min(...centers),
            minTop: Math.min(...rects.map(r => r.top)),
            maxBottom: Math.max(...rects.map(r => r.bottom)),
            minLeft: Math.min(...rects.map(r => r.left)),
            maxRight: Math.max(...rects.map(r => r.right)),
            maxOverlap,
            navTop: box.top,
            navBottom: box.bottom,
            navLeft: box.left,
            navRight: box.right,
            readerLeft: readerBox.left,
            readerRight: readerBox.right,
            readerTop: readerBox.top,
            readerBottom: readerBox.bottom,
            standalone: standaloneBox,
        }
    }""")
    assert metrics["height"] <= 50
    assert metrics["scrollWidth"] <= metrics["clientWidth"] + 1
    assert metrics["findScrollWidth"] <= metrics["findClientWidth"] + 1
    assert metrics["findChildrenMaxRight"] <= metrics["findRight"] + 1
    assert metrics["maxCenterDelta"] <= 4
    assert metrics["minTop"] >= metrics["navTop"] - 1
    assert metrics["maxBottom"] <= metrics["navBottom"] + 1
    assert metrics["minLeft"] >= metrics["navLeft"] - 1
    assert metrics["maxRight"] <= metrics["navRight"] + 1
    assert metrics["navLeft"] >= metrics["readerLeft"] - 1
    assert metrics["navRight"] <= metrics["readerRight"] + 1
    assert metrics["maxOverlap"] <= 0.5
    if metrics["standalone"] and metrics["standalone"]["position"] == "absolute":
        badge = metrics["standalone"]
        assert badge["left"] >= metrics["readerLeft"] - 1
        assert badge["right"] <= metrics["readerRight"] + 1
        assert badge["top"] >= metrics["navBottom"] - 1
        assert badge["bottom"] <= metrics["readerBottom"] + 1
    return metrics["height"]


def _usable_input_width(query):
    return query.evaluate("""input => {
        const rect = input.getBoundingClientRect()
        const style = getComputedStyle(input)
        return rect.width - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
    }""")


def test_compact_find_toolbar_interactions(page, output_path):
    viewer = PDFViewer(object=survey(), width=440, height=500)
    set_query = pn.ui.Button(label="Search from Python")
    set_query.on_click(lambda _: setattr(viewer, "search_query", "Sandbar"))
    clear_query = pn.ui.Button(label="Clear from Python")
    clear_query.on_click(lambda _: setattr(viewer, "search_query", ""))
    serve_component(page, pn.ui.Column(pn.ui.Row(set_query, clear_query), viewer))
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")

    find_toggle = reader.get_by_role("button", name="Find in PDF")
    query = reader.get_by_role("searchbox")
    prev_match = reader.get_by_role("button", name="Previous match")
    next_match = reader.get_by_role("button", name="Next match")

    # Starts collapsed in a single toolbar row.
    expect(find_toggle).to_be_visible()
    expect(find_toggle).to_have_attribute("aria-expanded", "false")
    expect(query).to_be_hidden()
    expect(prev_match).to_be_hidden()
    expect(next_match).to_be_hidden()
    collapsed_height = _assert_single_row_toolbar(reader)

    # Clicking the search button expands inline in the same row and focuses the field.
    find_toggle.click()
    expect(find_toggle).to_have_attribute("aria-expanded", "true")
    expect(query).to_be_visible()
    expect(query).to_be_focused()
    expect(prev_match).to_be_disabled()
    expect(next_match).to_be_disabled()
    expanded_height = _assert_single_row_toolbar(reader)
    assert expanded_height == pytest.approx(collapsed_height, abs=1)
    assert query.bounding_box()["width"] >= 80

    # Searching highlights matches and previous/next buttons navigate pages.
    query.fill("Lagoon")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    expect(reader.locator(".highlight.selected")).to_have_text("Lagoon")
    page.mouse.move(0, 0)
    reader.screenshot(path=f"{output_path}/compact-find-light.png")
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    # The panel.ui host's dark Material paper, not the standalone palette.
    expect(reader.locator("nav")).to_have_css("background-color", "rgb(18, 18, 18)")
    reader.screenshot(path=f"{output_path}/compact-find-dark.png")
    page.evaluate("delete document.documentElement.dataset.theme")
    expect(prev_match).to_be_enabled()
    expect(next_match).to_be_enabled()
    next_match.click()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 02")
    expect(reader.locator(".pdf-find output")).to_have_text("2/3")
    prev_match.click()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")

    # Escape collapses the field, clears search and highlights, and returns focus to the button.
    page.keyboard.press("Escape")
    expect(find_toggle).to_have_attribute("aria-expanded", "false")
    expect(query).to_be_hidden()
    expect(find_toggle).to_be_focused()
    expect(reader.locator(".highlight")).to_have_count(0)
    wait_until(lambda: viewer.search_query == "", page)
    assert _assert_single_row_toolbar(reader) == pytest.approx(collapsed_height, abs=1)

    # Ctrl+F and Cmd+F expand when the viewer has focus; clearing collapses again.
    reader.focus()
    reader.press("Meta+f")
    expect(find_toggle).to_have_attribute("aria-expanded", "true")
    expect(query).to_be_focused()
    query.fill("Marsh")
    expect(reader.locator(".highlight.selected")).to_have_text("Marsh")
    query.fill("")
    expect(find_toggle).to_have_attribute("aria-expanded", "false")
    expect(query).to_be_hidden()
    expect(find_toggle).to_be_focused()
    expect(reader.locator(".highlight")).to_have_count(0)
    wait_until(lambda: viewer.search_query == "", page)

    # Clicking the search toggle while expanded closes and clears it.
    reader.focus()
    reader.press("Control+f")
    expect(query).to_be_focused()
    query.fill("Inlet")
    expect(reader.locator(".highlight.selected")).to_have_text("Inlet")
    find_toggle.click()
    expect(find_toggle).to_have_attribute("aria-expanded", "false")
    expect(query).to_be_hidden()
    expect(reader.locator(".highlight")).to_have_count(0)
    wait_until(lambda: viewer.search_query == "", page)

    # Closing an already empty find field collapses it and restores focus via both Escape and toggle.
    find_toggle.click()
    expect(query).to_be_focused()
    page.keyboard.press("Escape")
    expect(find_toggle).to_have_attribute("aria-expanded", "false")
    expect(query).to_be_hidden()
    expect(find_toggle).to_be_focused()

    find_toggle.click()
    expect(query).to_be_focused()
    find_toggle.click()
    expect(find_toggle).to_have_attribute("aria-expanded", "false")
    expect(query).to_be_hidden()
    expect(find_toggle).to_be_focused()

    # Setting search_query from Python expands the field; clearing it collapses it.
    page.get_by_role("button", name="Search from Python").click()
    expect(find_toggle).to_have_attribute("aria-expanded", "true")
    expect(query).to_be_visible()
    expect(query).to_have_value("Sandbar")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    expect(reader.locator(".highlight.selected")).to_have_text("Sandbar")
    assert _assert_single_row_toolbar(reader) == pytest.approx(collapsed_height, abs=1)

    page.get_by_role("button", name="Clear from Python").click()
    expect(find_toggle).to_have_attribute("aria-expanded", "false")
    expect(query).to_be_hidden()
    expect(reader.locator(".highlight")).to_have_count(0)


def test_initial_search_query_starts_expanded(page):
    serve_component(page, PDFViewer(object=survey(), width=440, height=500, search_query="Sandbar"))
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")
    expect(reader.get_by_role("button", name="Find in PDF")).to_have_attribute("aria-expanded", "true")
    expect(reader.get_by_role("searchbox")).to_be_visible()
    expect(reader.get_by_role("searchbox")).to_have_value("Sandbar")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    expect(reader.locator(".highlight.selected")).to_have_text("Sandbar")
    _assert_single_row_toolbar(reader)


@pytest.mark.parametrize("width", [320, 360, 440, 480, 540, 600, 820])
def test_toolbar_stays_single_row_across_widths(page, width):
    serve_component(page, PDFViewer(object=survey(), width=width, height=420))
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")
    expect(reader.locator(".pdf-page-controls output")).to_have_attribute("aria-label", "Page 1 of 3")
    collapsed = _assert_single_row_toolbar(reader)
    reader.get_by_role("button", name="Find in PDF").click()
    query = reader.get_by_role("searchbox")
    query.fill("Lagoon")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    expect(reader.locator(".pdf-find output")).to_have_attribute("aria-label", "Match 1 of 3")
    expanded = _assert_single_row_toolbar(reader)
    assert expanded == pytest.approx(collapsed, abs=1)
    assert _usable_input_width(query) >= 64


def _dense_survey(count=300, lines=10):
    data = BytesIO()
    canvas = Canvas(data, pagesize=(480, 520), invariant=True, pageCompression=0)
    for number in range(1, count + 1):
        canvas.setFont("Helvetica", 12)
        canvas.drawString(40, 470, f"PLOT {number:03}")
        for i in range(lines):
            canvas.drawString(40, 430 - i * 24, "Here we see the estuary.")
        canvas.showPage()
    canvas.save()
    return data.getvalue()


def test_narrow_toolbar_long_document(page, output_path):
    """Long page/match labels stay non-overlapping with a usable search field at 320 px."""
    # 300-page live viewer at page 250 with 320 px width.
    serve_component(
        page, PDFViewer(object=survey(300), page=250, search_query="Lagoon", width=320, height=420)
    )
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 250")
    expect(reader.locator(".pdf-find output")).to_have_text("250/300", timeout=15000)
    expect(reader.locator(".pdf-find output")).to_have_attribute("aria-label", "Match 250 of 300")
    page_output = reader.locator(".pdf-page-controls output")
    expect(page_output).to_have_text("250/300")
    expect(page_output).to_have_attribute("aria-label", "Page 250 of 300")
    query = reader.get_by_role("searchbox")
    expect(query).to_be_visible()
    expect(reader.get_by_role("button", name="Previous match")).to_be_visible()
    expect(reader.get_by_role("button", name="Next match")).to_be_visible()
    expanded_height = _assert_single_row_toolbar(reader)
    assert _usable_input_width(query) >= 64
    reader.screenshot(path=f"{output_path}/narrow-300p-expanded.png")

    # Collapsing search keeps the 320 px toolbar single-row and unclipped.
    query.focus()
    page.keyboard.press("Escape")
    expect(query).to_be_hidden()
    collapsed_height = _assert_single_row_toolbar(reader)
    assert collapsed_height == pytest.approx(expanded_height, abs=1)


@pytest.mark.parametrize(
    (
        "kind",
        "page_num",
        "width",
        "search_query",
        "expected_match",
        "expected_match_label",
        "next_match_text",
        "next_match_label",
        "expected_page_label",
        "page_marker",
    ),
    [
        ("short", 2, 320, "Lagoon", "2/3", "Match 2 of 3", "3/3", "Match 3 of 3", "Page 2 of 3", "SITE 02"),
        (
            "survey300",
            250,
            320,
            "e",
            "2740/3300",
            "Match 2740 of 3300",
            "2741/3300",
            "Match 2741 of 3300",
            "Page 250 of 300",
            "SITE 250",
        ),
        (
            "survey300",
            250,
            710,
            "e",
            "2740/3300",
            "Match 2740 of 3300",
            "2741/3300",
            "Match 2741 of 3300",
            "Page 250 of 300",
            "SITE 250",
        ),
        (
            "dense300",
            250,
            320,
            "e",
            "17431",
            "Match 17431 of 21000",
            "17432",
            "Match 17432 of 21000",
            "Page 250 of 300",
            "PLOT 250",
        ),
        (
            "dense1000",
            1000,
            320,
            "e",
            "69931",
            "Match 69931 of 70000",
            "69932",
            "Match 69932 of 70000",
            "Page 1000 of 1000",
            "PLOT 1000",
        ),
        (
            "dense1000",
            1000,
            260,
            "e",
            "69931",
            "Match 69931 of 70000",
            "69932",
            "Match 69932 of 70000",
            "Page 1000 of 1000",
            "PLOT 1000",
        ),
        (
            "dense300",
            250,
            710,
            "e",
            "17431/21000",
            "Match 17431 of 21000",
            "17432/21000",
            "Match 17432 of 21000",
            "Page 250 of 300",
            "PLOT 250",
        ),
        (
            "dense300",
            250,
            740,
            "e",
            "17431/21000",
            "Match 17431 of 21000",
            "17432/21000",
            "Match 17432 of 21000",
            "Page 250 of 300",
            "PLOT 250",
        ),
        (
            "dense300",
            250,
            780,
            "e",
            "17431/21000",
            "Match 17431 of 21000",
            "17432/21000",
            "Match 17432 of 21000",
            "Page 250 of 300",
            "PLOT 250",
        ),
    ],
)
def test_standalone_toolbar_search_and_counts(
    page,
    tmp_path,
    output_path,
    kind,
    page_num,
    width,
    search_query,
    expected_match,
    expected_match_label,
    next_match_text,
    next_match_label,
    expected_page_label,
    page_marker,
):
    """Standalone exports keep the badge clear of Next match across widths and match-count lengths."""
    if kind == "short":
        pdf_bytes = survey()
    elif kind == "survey300":
        pdf_bytes = survey(300)
    elif kind == "dense300":
        pdf_bytes = _dense_survey(300, lines=10)
    else:
        pdf_bytes = _dense_survey(1000, lines=10)
    (tmp_path / "doc.pdf").write_bytes(pdf_bytes)
    exported = tmp_path / f"standalone-{kind}-{width}.html"
    initial_query = "" if kind == "short" else search_query
    subprocess.run(
        [
            sys.executable,
            "-c",
            f"""
from pathlib import Path
from panel_pdf import PDFViewer
viewer = PDFViewer(
    object=Path('doc.pdf'),
    page={page_num},
    search_query={initial_query!r},
    width={width},
    height=420,
)
viewer.save({exported.name!r}, resources='inline')
""",
        ],
        cwd=tmp_path,
        check=True,
    )
    page.goto(exported.as_uri())
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text(page_marker, timeout=15000)
    expect(reader.get_by_text("Browser only")).to_be_visible()

    if not initial_query:
        collapsed_standalone = _assert_single_row_toolbar(reader)
        reader.get_by_role("button", name="Find in PDF").click()
        query = reader.get_by_role("searchbox")
        query.fill(search_query)
    else:
        collapsed_standalone = None
        query = reader.get_by_role("searchbox")

    page_output = reader.locator(".pdf-page-controls output")
    match_output = reader.locator(".pdf-find output")
    expect(match_output).to_have_text(expected_match, timeout=15000)
    expect(match_output).to_have_attribute("aria-label", expected_match_label)
    expect(match_output).to_have_attribute("title", expected_match_label)
    expect(page_output).to_have_attribute("aria-label", expected_page_label)
    expect(page_output).to_have_attribute("title", expected_page_label)
    expect(reader.get_by_text("Browser only")).to_be_visible()
    expanded_standalone = _assert_single_row_toolbar(reader)
    if collapsed_standalone is not None:
        assert expanded_standalone == pytest.approx(collapsed_standalone, abs=1)
    assert _usable_input_width(query) >= 64
    if kind == "short":
        reader.screenshot(path=f"{output_path}/narrow-standalone-expanded.png")

    prev_match = reader.get_by_role("button", name="Previous match")
    next_match = reader.get_by_role("button", name="Next match")
    expect(prev_match).to_be_visible()
    expect(next_match).to_be_visible()
    expect(next_match).to_be_enabled()
    if width < 320:
        expect(reader.locator("nav")).to_have_class(re.compile(r"\bpdf-clip-counts\b"))
        expect(page_output).to_have_css("text-overflow", "ellipsis")
        expect(match_output).to_have_css("text-overflow", "ellipsis")
    reader_box = reader.bounding_box()
    for button in (prev_match, next_match):
        box = button.bounding_box()
        assert box["width"] >= 18
        assert box["x"] >= reader_box["x"] - 1
        assert box["x"] + box["width"] <= reader_box["x"] + reader_box["width"] + 1
    next_match.click()
    expect(match_output).to_have_text(next_match_text, timeout=10000)
    expect(match_output).to_have_attribute("aria-label", next_match_label)
    expect(match_output).to_have_attribute("title", next_match_label)
    _assert_single_row_toolbar(reader)
    assert _usable_input_width(query) >= 64
    for button in (prev_match, next_match):
        box = button.bounding_box()
        assert box["width"] >= 18
        assert box["x"] >= reader_box["x"] - 1
        assert box["x"] + box["width"] <= reader_box["x"] + reader_box["width"] + 1


def test_narrow_view_menu_and_resize_focus(page):
    """Collapsing zoom/rotate into the menu preserves focus and lets users zoom without clearing matches."""
    viewer = PDFViewer(object=survey(), sizing_mode="stretch_width", height=420, search_query="Lagoon")
    page.set_viewport_size({"width": 640, "height": 600})
    serve_component(page, viewer)
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    expect(reader.locator(".highlight.selected")).to_have_text("Lagoon")

    zoom_in = reader.get_by_role("button", name="Zoom in")
    view_toggle = reader.get_by_role("button", name="Zoom and rotate")
    expect(zoom_in).to_be_visible()
    expect(view_toggle).to_be_hidden()

    # Focus Zoom in while searching at 640 px, then narrow to 440 px: focus transfers to the menu trigger.
    zoom_in.focus()
    expect(zoom_in).to_be_focused()
    page.set_viewport_size({"width": 440, "height": 600})
    expect(view_toggle).to_be_visible()
    expect(view_toggle).to_be_focused()
    _assert_single_row_toolbar(reader)

    # Viewer shortcuts keep working immediately after resize.
    page.keyboard.press("+")
    wait_until(lambda: viewer.zoom == 1.25, page)
    page.keyboard.press("r")
    wait_until(lambda: viewer.rotation == 90, page)
    expect(reader.locator(".highlight.selected")).to_have_text("Lagoon")

    # Pointer users can open the labelled menu to zoom and rotate without clearing the active search.
    view_toggle.click()
    expect(view_toggle).to_have_attribute("aria-expanded", "true")
    expect(zoom_in).to_be_visible()
    menu_box = reader.locator(".pdf-zoom-controls").bounding_box()
    reader_box = reader.bounding_box()
    assert menu_box["x"] >= reader_box["x"] - 1
    assert menu_box["x"] + menu_box["width"] <= reader_box["x"] + reader_box["width"] + 1
    zoom_in.click()
    wait_until(lambda: viewer.zoom == 1.5, page)
    reader.get_by_role("button", name="Rotate clockwise").click()
    wait_until(lambda: viewer.rotation == 180, page)
    expect(reader.get_by_role("searchbox")).to_have_value("Lagoon")
    expect(reader.locator(".highlight.selected")).to_have_text("Lagoon")

    # Escape closes the menu first without closing search.
    page.keyboard.press("Escape")
    expect(view_toggle).to_have_attribute("aria-expanded", "false")
    expect(view_toggle).to_be_focused()
    expect(reader.get_by_role("searchbox")).to_be_visible()
    expect(reader.locator(".highlight.selected")).to_have_text("Lagoon")

    # At 320 px, Fit width remains reachable via the menu without clearing the selected match.
    page.set_viewport_size({"width": 320, "height": 600})
    expect(view_toggle.locator(".pdf-view-icon")).to_be_visible()
    _assert_single_row_toolbar(reader)
    expect(view_toggle).to_be_visible()
    expect(view_toggle).to_be_focused()
    view_toggle.click()
    fit_width = reader.get_by_role("button", name="Fit width")
    expect(fit_width).to_be_visible()
    fit_width.click()
    wait_until(lambda: viewer.zoom == 1.0, page)
    expect(reader.locator(".highlight.selected")).to_have_text("Lagoon")
    page.keyboard.press("Escape")
    expect(view_toggle).to_be_focused()

    # Widening back restores inline zoom controls and keeps focus in the viewer.
    page.set_viewport_size({"width": 640, "height": 600})
    expect(view_toggle).to_be_hidden()
    expect(fit_width).to_be_visible()
    expect(fit_width).to_be_focused()


def test_scoped_shortcuts_and_two_way_sync(page):
    left, right = (PDFViewer(object=survey(), width=480) for _ in range(2))
    change = pn.ui.Button(label="Set from Python")
    change.on_click(lambda _: left.param.update(rotation=180, zoom=0.75, search_query="SITE 03"))
    serve_component(page, pn.ui.Column(change, pn.ui.Row(left, right)))
    first = page.locator(".pdf-reader").first
    expect(page.locator(".textLayer")).to_have_count(2)
    first.press("ArrowRight")
    expect(first.locator(".textLayer")).to_contain_text("SITE 02")
    width = first.locator(".pdf-pages").evaluate("pages => pages.clientWidth")
    first.press("+")
    first.press("Shift+R")
    wait_until(lambda: (left.page, left.zoom, left.rotation) == (2, 1.25, 90), page)
    expect(first.locator(".textLayer")).to_have_attribute("data-main-rotation", "90")
    # Zoom the paper inside the scrollable viewport, not the grid column itself.
    assert first.locator(".pdf-page").evaluate("paper => paper.parentElement.clientWidth") == width
    first.press("Control+Shift+F")
    expect(first).to_be_focused()
    first.press("Control+F")
    query = first.get_by_role("searchbox")
    expect(query).to_be_focused()
    query.fill("Lagoon")
    query.press("ArrowLeft")
    wait_until(lambda: left.search_query == "Lagoon", page)
    expect(first.locator(".highlight.selected")).to_be_visible()
    assert left.page == 2
    query.press("Enter")
    wait_until(lambda: left.page == 3, page)
    query.press("Shift+Enter")
    wait_until(lambda: left.page == 2, page)
    assert (right.page, right.zoom, right.rotation, right.search_query) == (1, 1, 0, "")
    page.get_by_text("Set from Python").click()
    expect(query).to_have_value("SITE 03")
    expect(first.get_by_role("button", name="Fit width")).to_have_text("75%")
    expect(first.locator(".textLayer")).to_have_attribute("data-main-rotation", "180")
    expect(first.locator(".textLayer")).to_contain_text("SITE 03")
    wait_until(lambda: left.page == 3, page)


def test_hidden_viewer_stops_drawing(page):
    viewer = PDFViewer(object=survey(), width=760)
    toggle = pn.ui.Button(label="Toggle viewer")
    toggle.on_click(lambda _: setattr(viewer, "visible", not viewer.visible))
    serve_component(page, pn.ui.Column(toggle, viewer))
    expect(page.locator(".textLayer")).to_be_visible()
    page.get_by_role("button", name="Thumbnails").click()
    expect(page.locator("aside canvas").first).to_be_visible()
    page.get_by_text("Toggle viewer").click()
    expect(page.locator(".pdf-reader canvas")).to_have_count(0)
    page.get_by_text("Toggle viewer").click()
    expect(page.locator(".textLayer")).to_be_visible()
    expect(page.locator("aside canvas").first).to_be_visible()


def test_static_inline_export(page, tmp_path):
    """All viewer resources and interactions survive without any Python process."""
    # Panel remembers optional UI extensions imported earlier in this process.
    # Export in a fresh session so the file contains only this component.
    (tmp_path / "survey.pdf").write_bytes(survey())
    path = tmp_path / "reader.html"
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
from panel_pdf import PDFViewer
viewer = PDFViewer(object=Path('survey.pdf'), width=720)
viewer.save('reader.html', resources='inline')
""",
        ],
        cwd=tmp_path,
        check=True,
    )
    page.goto(path.as_uri())
    expect(page.get_by_text("Browser only")).to_be_visible()
    expect(page.locator(".textLayer")).to_contain_text("SITE 01")
    page.get_by_role("button", name="Next page").click()
    expect(page.locator(".textLayer")).to_contain_text("SITE 02")
    assert page.workers[0].url.startswith("blob:")


@pytest.mark.timeout(90)
@pytest.mark.parametrize("inline", [False, True])
def test_live_notebook(page, tmp_path, output_path, inline):
    """Use a real IPython kernel, local extension URLs and a round trip through a Python watcher."""
    pytest.importorskip("jupyterlab")
    import nbformat

    (tmp_path / "survey.pdf").write_bytes(survey())
    notebook = nbformat.v4.new_notebook(
        metadata={"kernelspec": {"name": "python3", "language": "python", "display_name": "Python 3"}},
        cells=[
            nbformat.v4.new_code_cell(f"""from pathlib import Path
import panel as pn
from panel_pdf import PDFViewer

pn.extension(inline={inline}, notebook_resources='jupyter')
viewer = PDFViewer(object=Path('survey.pdf'), width=760, height=530)
viewer.param.watch(lambda e: setattr(viewer, 'search_query', f'SITE {{e.new:02}}'), 'page')
viewer""")
        ],
    )
    nbformat.write(notebook, tmp_path / "survey.ipynb")
    runtime = tmp_path / ".runtime"
    env = dict(os.environ, JUPYTER_RUNTIME_DIR=str(runtime), JUPYTER_CONFIG_DIR=str(tmp_path / ".config"))
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "jupyterlab",
            "--no-browser",
            "--ServerApp.ip=127.0.0.1",
            "--LabApp.extension_manager=readonly",
        ],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        info = runtime / f"jpserver-{server.pid}.json"
        wait_until(lambda: info.exists() or server.poll() is not None, page, timeout=30000)
        details = json.loads(info.read_text())
        page.set_viewport_size({"width": 1320, "height": 1060})
        page.goto(details["url"] + "lab/tree/survey.ipynb")
        login = page.locator("input[name=password]").first
        login.fill(details["token"])
        login.press("Enter")
        expect(page.get_by_role("button", name="Python 3 (ipykernel) | Idle")).to_be_visible(timeout=30000)
        page.get_by_role("button", name="Run this cell and advance").click()
        reader = page.locator(".pdf-reader")
        expect(reader.locator(".textLayer")).to_contain_text("SITE 01", timeout=20000)
        expect(reader.get_by_text("Browser only")).to_be_hidden()
        if inline:
            assert any(w.url.startswith("blob:") for w in page.workers)
        else:
            assert any("/panel-preview/static/extensions/panel-pdf/" in w.url for w in page.workers)
        reader.get_by_role("button", name="Next page").click()
        expect(reader.get_by_role("searchbox")).to_have_value("SITE 02")
        expect(reader.locator(".highlight.selected").first).to_be_visible()
        if not inline:
            page.locator(".jp-Notebook .jp-CodeCell").first.scroll_into_view_if_needed()
            page.screenshot(
                path=f"{output_path}/notebook.png", clip={"x": 0, "y": 0, "width": 1320, "height": 900}
            )
    finally:
        server.terminate()
        server.wait(timeout=15)


ICON_BUTTONS = [
    "Thumbnails",
    "Previous page",
    "Next page",
    "Zoom out",
    "Zoom in",
    "Rotate clockwise",
    "Find in PDF",
    "Previous match",
    "Next match",
]

TYPE_SCALES = {
    "light": {
        "typography": {
            "fontFamily": "Arial",
            "body2": {"fontSize": "0.875rem"},
            "caption": {"fontSize": "0.75rem"},
        }
    },
    "dark": {
        "typography": {
            "fontFamily": "monospace",
            "body2": {"fontSize": "1.125rem"},
            "caption": {"fontSize": "1rem"},
        }
    },
}


def test_toolbar_follows_host_material_theme(page):
    viewer = PDFViewer(object=survey(), width=480)
    serve_component(page, pn.ui.Column(pn.ui.ThemeToggle(value=False), viewer))
    reader = page.locator(".pdf-reader")
    nav = reader.locator("nav")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")
    expect(nav).to_have_css("background-color", "rgb(255, 255, 255)")
    expect(nav).to_have_css("color", "rgba(0, 0, 0, 0.87)")
    expect(nav).to_have_css("border-bottom-color", "rgba(0, 0, 0, 0.12)")
    expect(nav).to_have_css("font-family", "Roboto, Helvetica, Arial, sans-serif")
    expect(nav).to_have_css("font-size", "14px")
    expect(reader.locator(".pdf-page-controls output")).to_have_css("color", "rgba(0, 0, 0, 0.6)")
    thumbs = reader.get_by_role("button", name="Thumbnails")
    thumbs.click()
    page.mouse.move(1, 1)
    expect(thumbs).to_have_css("color", "rgb(25, 118, 210)")
    expect(thumbs).to_have_css("background-color", "color(srgb 0.0980392 0.462745 0.823529 / 0.12)")

    page.get_by_role("button", name="Toggle theme").click()
    page.mouse.move(1, 1)
    expect(nav).to_have_css("background-color", "rgb(18, 18, 18)")
    expect(nav).to_have_css("color", "rgb(255, 255, 255)")
    expect(nav).to_have_css("border-bottom-color", "rgba(255, 255, 255, 0.12)")
    expect(thumbs).to_have_css("color", "rgb(144, 202, 249)")
    expect(thumbs).to_have_css("background-color", "color(srgb 0.564706 0.792157 0.976471 / 0.12)")
    expect(reader.locator(".pdf-page").first).to_have_css("background-color", "rgb(255, 255, 255)")


def test_standalone_selected_button_uses_own_accent(page):
    page.emulate_media(color_scheme="light")
    serve_component(page, PDFViewer(object=survey(), width=600))
    thumbs = page.get_by_role("button", name="Thumbnails")
    expect(thumbs).to_be_enabled()
    thumbs.click()
    page.mouse.move(1, 1)
    expect(thumbs).to_have_css("color", "rgb(22, 76, 149)")
    expect(thumbs).to_have_css("background-color", "color(srgb 0.0862745 0.298039 0.584314 / 0.12)")


def test_toolbar_refits_when_host_font_changes(page):
    viewer = PDFViewer(object=survey(), width=570, height=420, search_query="Lagoon")
    app = pn.ui.Page(main=[viewer], theme_config=TYPE_SCALES)
    serve_component(page, app)
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    _assert_single_row_toolbar(reader)
    for font in ("monospace", "Arial", "monospace"):
        page.get_by_role("button", name="Toggle theme").click()
        expect(reader.locator("nav")).to_have_css("font-family", font)
        wait_until(lambda: _toolbar_fits(reader), page)
        _assert_single_row_toolbar(reader)
        expect(reader.get_by_role("button", name="Next match")).to_be_visible()


LATE_FONTS = {
    "letters": ("LettersOnly, Arial", "U+0041-005A, U+0061-007A", "Page"),
    "percent": ("Symbols, monospace", "U+0025", "%"),
}


@pytest.mark.parametrize(
    "glyphs,width",
    [("letters", 570), ("letters", 585), ("letters", 590), ("letters", 595), ("percent", 405)],
)
def test_toolbar_refits_when_a_web_font_loads_late(page, glyphs, width):
    import base64
    import pathlib

    import reportlab

    family, unicode_range, sample = LATE_FONTS[glyphs]
    name = family.split(",")[0]
    font = pathlib.Path(reportlab.__file__).parent / "fonts" / "VeraBd.ttf"
    data = base64.b64encode(font.read_bytes()).decode()
    typography = {
        "fontFamily": family,
        "body2": {"fontSize": "1.125rem"},
        "caption": {"fontSize": "1rem"},
    }
    theme = {"light": {"typography": typography}, "dark": {"typography": typography}}
    viewer = PDFViewer(object=survey(), width=width, height=420, search_query="Lagoon")
    serve_component(page, pn.ui.Page(main=[viewer], theme_config=theme))
    reader = page.locator(".pdf-reader")
    nav = reader.locator("nav")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    wait_until(lambda: _toolbar_fits(reader), page)
    tier = nav.get_attribute("class")
    page.evaluate(
        """([data, name, range]) => {
            const style = document.createElement('style')
            style.id = 'late-font'
            style.textContent = `@font-face { font-family: ${name};
                src: url(data:font/ttf;base64,${data});
                unicode-range: ${range}; }`
            document.head.append(style)
        }""",
        [data, name, unicode_range],
    )
    page.evaluate("([name, sample]) => document.fonts.load(`16px ${name}`, sample)", [name, sample])
    wait_until(lambda: _toolbar_fits(reader), page)
    _assert_single_row_toolbar(reader)
    expect(reader.get_by_role("button", name="Next match")).to_be_visible()
    page.evaluate("document.getElementById('late-font').remove()")
    wait_until(lambda: nav.get_attribute("class") == tier, page)
    wait_until(lambda: _toolbar_fits(reader), page)
    _assert_single_row_toolbar(reader)
    expect(reader.get_by_role("button", name="Next match")).to_be_visible()


def _toolbar_fits(reader):
    return reader.evaluate("""reader => {
        const nav = reader.querySelector('nav')
        const right = reader.getBoundingClientRect().right
        const next = reader.querySelector('[aria-label="Next match"]').getBoundingClientRect()
        return nav.scrollWidth <= nav.clientWidth + 1 && next.width > 0 && next.right <= right + 1
    }""")


def _font_sizes(reader):
    return reader.evaluate("""reader => {
        const size = selector => {
            const el = reader.querySelector(selector)
            return el && el.getBoundingClientRect().width ? getComputedStyle(el).fontSize : null
        }
        return {
            page: size('.pdf-page-controls output'),
            input: size('.pdf-find input'),
            matches: size('.pdf-find output'),
            view: size('.pdf-view-label'),
            zoom: size('.pdf-zoom'),
        }
    }""")


@pytest.mark.parametrize("width", [320, 480])
def test_compact_controls_follow_host_type_scale(page, width):
    viewer = PDFViewer(object=survey(), width=width, height=420, search_query="Lagoon")
    serve_component(page, pn.ui.Page(main=[viewer], theme_config=TYPE_SCALES["dark"]))
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    toggle = reader.locator(".pdf-view-toggle")
    if toggle.is_visible():
        toggle.click()
    expect(reader.get_by_role("button", name="Zoom in")).to_be_visible()
    sizes = _font_sizes(reader)
    assert sizes["input"] == "18px", sizes
    assert {sizes[key] for key in ("page", "matches", "zoom")} == {"16px"}, sizes
    assert sizes["view"] in (None, "16px"), sizes


def _icon_metrics(reader):
    return reader.evaluate(
        """(reader, labels) => {
            const toggle = reader.querySelector('.pdf-view-toggle')
            const buttons = labels.map(label => reader.querySelector(`nav button[aria-label="${label}"]`))
            const toggleBox = toggle.getBoundingClientRect()
            const viewLabel = toggle.querySelector('.pdf-view-label')
            const labelShown = getComputedStyle(viewLabel).display !== 'none'
                && viewLabel.getBoundingClientRect().width > 0
            if (toggleBox.width > 0 && !toggle.hidden && !labelShown) buttons.push(toggle)
            return buttons.map(button => {
                const box = button.getBoundingClientRect()
                const icons = [...button.querySelectorAll('svg.pdf-icon')]
                    .filter(svg => getComputedStyle(svg).display !== 'none')
                const icon = icons[0]?.getBoundingClientRect()
                return {
                    label: button.getAttribute('aria-label'),
                    visible: box.width > 0 && !button.closest('[hidden]'),
                    text: button.innerText.trim(),
                    icons: icons.length,
                    button: [Math.round(box.width), Math.round(box.height)],
                    icon: icon && [Math.round(icon.width), Math.round(icon.height)],
                }
            })
        }""",
        ICON_BUTTONS,
    )


@pytest.mark.parametrize("width", [240, 320, 480, 900])
def test_toolbar_icons_share_one_set_and_size(page, width):
    serve_component(page, PDFViewer(object=survey(), width=width, height=420, search_query="Lagoon"))
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".pdf-find output")).to_have_attribute("aria-label", "Match 1 of 3")
    toggle = reader.locator(".pdf-view-toggle")
    if toggle.is_visible():
        toggle.click()
        expect(reader.get_by_role("button", name="Zoom in")).to_be_visible()
    metrics = _icon_metrics(reader)
    assert all(m["visible"] for m in metrics), metrics
    if width == 240:
        assert any(m["label"] in ("Zoom and rotate", "Thumbnails, zoom and rotate") for m in metrics), [
            (m["label"], m["button"]) for m in metrics
        ]
    for m in metrics:
        assert m["text"] == "", m
        assert m["icons"] == 1, m
    assert len({tuple(m["button"]) for m in metrics}) == 1, metrics
    assert len({tuple(m["icon"]) for m in metrics}) == 1, metrics
    button, icon = metrics[0]["button"], metrics[0]["icon"]
    assert icon[0] >= 18
    assert button[0] >= 21 and button[1] >= 32


@pytest.mark.parametrize("width", [320, 480, 900])
def test_frame_false_drops_outer_border_and_surface(page, width):
    viewer = PDFViewer(object=survey(), width=width, height=420, frame=False, search_query="Lagoon")
    serve_component(page, pn.ui.Page(main=[viewer]))
    reader = page.locator(".pdf-reader")
    nav = reader.locator("nav")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    expect(reader).to_have_css("border-top-width", "0px")
    expect(reader).to_have_css("border-radius", "0px")
    expect(nav).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    expect(nav).to_have_css("padding-left", "0px")
    expect(nav).to_have_css("padding-right", "0px")
    expect(nav).to_have_css("border-bottom-width", "1px")

    viewer.frame = True
    expect(reader).to_have_css("border-top-width", "1px")
    expect(reader).to_have_css("border-radius", "4px")
    expect(nav).not_to_have_css("padding-left", "0px")

    viewer.frame = False
    expect(reader).to_have_css("border-top-width", "0px")
    expect(nav).to_have_css("padding-left", "0px")
    expect(nav).to_have_css("padding-right", "0px")
    _assert_single_row_toolbar(reader)


def test_standalone_keeps_own_palette_and_frame(page):
    page.emulate_media(color_scheme="light")
    serve_component(page, PDFViewer(object=survey(), width=480))
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")
    expect(reader).to_have_css("border-top-width", "1px")
    expect(reader).to_have_css("border-radius", "8px")
    expect(reader).to_have_css("border-top-color", "rgb(203, 213, 225)")
    expect(reader.locator("nav")).to_have_css("color", "rgb(35, 52, 75)")
