from io import BytesIO
from urllib.parse import urlsplit

import panel as pn
import pytest
from panel.tests.util import serve_component, wait_until
from playwright.sync_api import expect
from reportlab.pdfbase.pdfdoc import PDFArray
from reportlab.pdfgen.canvas import Canvas

from panel_pdf import Highlight, PDFViewer

CELL = Highlight("south", 8, bbox=(298, 336, 339, 355), label="South basin temperature")
SKEW = (105, 242, 285, 250, 289, 272, 109, 264)
LINES = [(88, 256, 358, 256, 358, 275, 88, 275), (88, 232, 300, 232, 300, 251, 88, 251)]


@pytest.fixture(autouse=True)
def offline(page):
    errors = []

    def local_only(route):
        if urlsplit(route.request.url).hostname != "127.0.0.1":
            errors.append(route.request.url)
            route.abort()
        else:
            route.continue_()

    page.context.route("**/*", local_only)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        yield
    finally:
        pn.state.reset()
    assert not errors


@pytest.fixture(scope="module")
def report():
    data = BytesIO()
    canvas = Canvas(data, pagesize=(544, 736), cropBox=(32, 48, 512, 688), invariant=True)
    for number in range(1, 9):
        canvas.setFillColorRGB(0.06, 0.21, 0.36)
        canvas.setFont("Helvetica-Bold", 12)
        canvas.drawString(90, 490, f"ESTUARY SURVEY     /     SITE {number:02}")
        canvas.setFont("Helvetica-Bold", 24)
        canvas.drawString(90, 445, "Water temperature")
        canvas.setFont("Helvetica", 16)
        for name, y in [("North basin", 386), ("South basin", 340)]:
            canvas.drawString(90, y, name)
            canvas.drawString(300, y, "28.4")
            canvas.drawString(355, y, "°C")
            canvas.setStrokeColorRGB(0.65, 0.78, 0.81)
            canvas.line(90, y - 12, 410, y - 12)
        canvas.setFillColorRGB(0.05, 0.4, 0.42)
        canvas.drawString(90, 260, "Both basins reached the same peak.")
        canvas.drawString(90, 236, "The south basin cooled first.")
        if number == 4:
            canvas.linkRect("Last site", "last", [88, 380, 185, 402], relative=0)
        elif number == 8:
            canvas.bookmarkPage("last")
        canvas.showPage()
        # ReportLab has no UserUnit setter. Rotate the page, not the content stream.
        pdf_page = canvas._doc.Pages.pages[-1]
        pdf_page.__NoDefault__ = [*pdf_page.__NoDefault__, "UserUnit"]
        pdf_page.MediaBox = PDFArray([-20, -10, 544, 736])
        pdf_page.UserUnit = 2
        pdf_page.Rotate = (number % 4) * 90
    canvas.save()
    return data.getvalue()


def test_exact_jump_click_keyboard_and_recycle(page, report, output_path):
    viewer = PDFViewer(object=report, highlights=[CELL], width=760, height=550)
    jump = pn.ui.Button(label="Show reading")
    jump.on_click(lambda _: viewer.scroll_to_highlight("south"))
    add = pn.ui.Button(label="Mark north")
    north = Highlight("north", 8, bbox=(298, 382, 339, 401))
    add.on_click(lambda _: setattr(viewer, "highlights", [CELL, north]))
    clicks, hovers = [], []
    viewer.on_event("highlight_click", lambda event: clicks.append(event.data["detail"]))
    viewer.on_event("highlight_hover", lambda event: hovers.append(event.data["detail"]))
    serve_component(page, pn.ui.Column(pn.ui.Row(jump, add), viewer))
    reader = page.locator(".pdf-reader")
    scroller = reader.locator(".pdf-pages")
    action = page.get_by_role("button", name="Show reading")
    target = reader.get_by_role("button", name=CELL.label)
    values = reader.get_by_text("28.4", exact=True)
    expect(values).to_have_count(2)
    expect(target).to_have_count(0)
    reader.get_by_role("button", name="Find in PDF").click()
    query = reader.get_by_role("searchbox")
    query.fill("28.4")
    expect(reader.locator(".highlight.selected")).to_be_visible()
    action.click()
    expect(target).to_be_in_viewport()
    expect(query).to_be_hidden()
    expect(reader.locator("input")).to_have_value("")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 08")
    assert viewer.page == 8
    box = target.bounding_box()
    area = scroller.bounding_box()
    assert box["y"] + box["height"] / 2 == pytest.approx(area["y"] + area["height"] / 2, abs=2)
    for index in (0, 1):
        value = values.nth(index).bounding_box()
        mid = value["y"] + value["height"] / 2
        assert (box["y"] < mid < box["y"] + box["height"]) == bool(index)
    reader.screenshot(path=f"{output_path}/second-reading.png", animations="disabled")
    values.first.click()
    values.last.click()
    expected = {"id": "south", "page": 8}
    wait_until(lambda: clicks == [expected] and hovers == [expected], page)
    scroller.focus()
    page.keyboard.press("Tab")
    expect(target).to_be_focused()
    page.keyboard.press("Enter")
    page.keyboard.press("Space")
    wait_until(lambda: clicks == [expected] * 3, page)
    scroller.evaluate("el => el.scrollTop = 0")
    page.get_by_role("button", name="Mark north").click()
    expect(reader.get_by_role("button", name="north")).to_be_attached()
    expect(target).to_have_class("active")
    assert scroller.evaluate("el => el.scrollTop") == 0
    action.click()
    wait_until(lambda: abs(target.bounding_box()["y"] - box["y"]) < 2, page)
    reader.get_by_role("button", name="Previous page").click()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 07")
    expect(target).to_have_count(0)
    action.click()
    expect(target).to_be_in_viewport()
    assert target.bounding_box()["y"] == pytest.approx(box["y"], abs=2)

    # Leave during a redraw before the renderer can finish the active page.
    reader.get_by_role("button", name="Find in PDF").click()
    reader.evaluate("""el => {
        el.querySelector('[aria-label="Zoom in"]').click()
        el.querySelector('[aria-label="Previous page"]').click()
        el.querySelector('input').focus()
    }""")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 07")
    expect(target).to_have_count(0)
    expect(query).to_be_focused()
    assert scroller.evaluate("el => el.scrollTop") == 0


def screen_points(page, quad, rotation):
    """Independent reference for the fixture's shifted 480 by 640 crop."""
    paper = page.locator(".pdf-page").bounding_box()
    scale = paper["width"] / (640 if rotation % 180 else 480)
    for x, y in zip(quad[::2], quad[1::2], strict=True):
        dx, dy = {
            0: (x - 32, 688 - y),
            90: (y - 48, x - 32),
            180: (512 - x, y - 48),
            270: (688 - y, 512 - x),
        }[rotation]
        yield paper["x"] + scale * dx
        yield paper["y"] + scale * dy


def polygon_points(polygon):
    return polygon.evaluate("""el => Array.from(el.points).flatMap(p => {
        const {x, y} = p.matrixTransform(el.getScreenCTM()); return [x, y]
    })""")


def test_corners_across_rotation_and_zoom(page, report):
    page.emulate_media(reduced_motion="reduce")
    skewed = Highlight("slope", 1, quads=[SKEW], color="teal", opacity=0.25)
    viewer = PDFViewer(object=report, width=760, height=600, highlights=[skewed], active_highlight="slope")
    serve_component(page, viewer)
    target = page.get_by_role("button", name="slope")
    polygon = target.locator("polygon")
    expect(target).to_be_in_viewport()
    assert target.evaluate("el => el.getAnimations().length") == 0
    for rotation in (90, 180, 270, 0):
        for button in ("Zoom in", "Zoom out", "Rotate clockwise"):
            actual = polygon_points(polygon)
            assert actual == pytest.approx(list(screen_points(page, SKEW, rotation)), abs=2)
            previous = polygon.element_handle()
            page.get_by_role("button", name=button).click()
            previous.wait_for_element_state("hidden")
            expect(target).to_be_in_viewport()


def test_rotated_drag_through_overlay(page, report, output_path):
    passage = Highlight("summary", 1, quads=LINES)
    viewer = PDFViewer(object=report, highlights=[passage], width=820, height=710)
    clicks, selections = [], []
    viewer.on_event("highlight_click", clicks.append)

    def mark_selection(event):
        detail = event.data["detail"]
        selections.append(detail)
        viewer.highlights = [passage, Highlight("roundtrip", detail["page"], quads=detail["quads"])]

    viewer.on_event("text_select", mark_selection)
    serve_component(page, viewer)
    reader = page.locator(".pdf-reader")
    first = reader.get_by_text("Both basins")
    last = reader.get_by_text("The south basin")
    expect(first).to_be_visible()
    a, b = first.bounding_box(), last.bounding_box()
    page.mouse.move(a["x"] + a["width"] / 2, a["y"] + 1)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] - 1, steps=20)
    page.mouse.up()
    wait_until(lambda: len(selections) == 1, page)
    detail = selections[0]
    assert not clicks
    assert detail["page"] == 1
    assert detail["text"] == page.evaluate("document.getSelection().toString()")
    assert " ".join(detail["text"].split()) == (
        "Both basins reached the same peak. The south basin cooled first."
    )
    assert len(detail["quads"]) == 2
    polygons = reader.get_by_role("button", name="roundtrip").locator("polygon")
    expect(polygons).to_have_count(2)
    for quad, rect, polygon in zip(detail["quads"], [a, b], polygons.all(), strict=True):
        x, y = rect["x"], rect["y"]
        right, bottom = x + rect["width"], y + rect["height"]
        expected = [x, bottom, right, bottom, right, y, x, y]
        assert list(screen_points(page, quad, 90)) == pytest.approx(expected, abs=2)
        assert polygon_points(polygon) == pytest.approx(expected, abs=2)
    # Exercise PDF.js's copy handler without overwriting the user's clipboard.
    copied = reader.locator(".textLayer").evaluate("""el => {
        const clipboardData = new DataTransfer()
        el.dispatchEvent(new ClipboardEvent('copy', {clipboardData, cancelable: true}))
        return clipboardData.getData('text/plain')
    }""")
    assert copied == detail["text"]
    reader.screenshot(path=f"{output_path}/rotated-selection.png")


def test_hit_order_gaps_and_document_links(page, report):
    highlights = [
        Highlight("both", 4, quads=LINES),
        Highlight("top", 4, quads=LINES[:1]),
        Highlight("under-link", 4, bbox=(88, 380, 185, 402)),
        CELL,
    ]
    viewer = PDFViewer(object=report, page=4, width=600, height=920, highlights=highlights)
    clicks = []
    viewer.on_event("highlight_click", lambda event: clicks.append(event.data["detail"]["id"]))
    serve_component(page, viewer)
    expect(page.locator(".pdf-link")).to_be_visible()
    for y in (265, 253, 240):
        page.mouse.click(*screen_points(page, (150, y), 0))
    page.locator(".pdf-link").click()
    expect(page.locator(".textLayer")).to_contain_text("SITE 08")
    page.get_by_text("28.4", exact=True).last.click()
    wait_until(lambda: "south" in clicks, page)
    assert clicks == ["top", "both", "south"]


def test_hit_testing_skips_unavailable_transforms(page, report):
    viewer = PDFViewer(object=report, page=8, highlights=[CELL], width=600)
    clicks = []
    viewer.on_event("highlight_click", lambda event: clicks.append(event.data["detail"]["id"]))
    serve_component(page, viewer)
    layer = page.locator(".pdf-highlight-layer")
    layer.evaluate("""svg => {
        const {x, y} = svg.querySelector('polygon').getBoundingClientRect()
        for (const matrix of [null, new DOMMatrix().scale(0)]) {
            svg.getScreenCTM = () => matrix
            svg.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, clientX: x, clientY: y}))
        }
        delete svg.getScreenCTM
    }""")
    page.get_by_text("28.4", exact=True).last.click()
    wait_until(lambda: clicks == ["south"], page)


def test_copy_menu_and_deselect_do_not_repeat_selection(page, report):
    viewer = PDFViewer(object=report, page=4, width=600, height=920)
    selections = []
    viewer.on_event("text_select", lambda event: selections.append(event.data["detail"]["text"]))
    serve_component(page, viewer)
    first = page.get_by_text("Both basins")
    first.dblclick()
    wait_until(lambda: len(selections) == 1, page)
    first.click(button="right")
    page.keyboard.press("Escape")
    first.click()
    assert page.evaluate("document.getSelection().isCollapsed")
    page.get_by_text("The south basin").dblclick()
    wait_until(lambda: selections[-1] != selections[0], page)
    assert len(selections) == 2


def test_shift_arrow_extends_selection_instead_of_turning_page(page, report):
    viewer = PDFViewer(object=report, page=4, width=600, height=920)
    selections = []
    viewer.on_event("text_select", lambda event: selections.append(event.data["detail"]))
    serve_component(page, viewer)
    page.get_by_text("Both basins").dblclick()
    wait_until(lambda: len(selections) == 1, page)
    # A key release during layout can see a collapsed page and a still-live text range.
    page.locator(".pdf-page").evaluate("""paper => {
        paper.getBoundingClientRect = () => new DOMRect()
        paper.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, shiftKey: true, key: 'ArrowRight'}))
        delete paper.getBoundingClientRect
    }""")
    page.keyboard.press("Shift+ArrowRight")
    wait_until(lambda: len(selections) > 1 or viewer.page != 4, page)
    assert viewer.page == 4
    assert selections[1]["text"] == page.evaluate("document.getSelection().toString()")
    assert selections[1]["text"] != selections[0]["text"]


def test_replacement_cancels_jump_and_keeps_focus(page, report):
    viewer = PDFViewer(object="/old.pdf", highlights=[CELL], active_highlight="south", width=760)
    replace = pn.ui.Button(label="New survey")
    replace.on_click(lambda _: viewer.param.update(object=report, page=1))
    mark = pn.ui.Button(label="Mark passage")
    passage = Highlight("summary", 1, quads=[SKEW], label="First line")
    mark.on_click(lambda _: viewer.param.update(highlights=[passage], active_highlight="summary"))
    pending = []
    page.route("**/old.pdf", pending.append)
    serve_component(page, pn.ui.Column(pn.ui.Row(replace, mark), viewer))
    wait_until(lambda: bool(pending), page)
    action = page.get_by_role("button", name="New survey")
    with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith("old.pdf")):
        action.click()
    expect(page.locator(".textLayer")).to_contain_text("SITE 01")
    expect(page.locator(".pdf-highlight-layer polygon")).to_have_count(0)
    assert viewer.active_highlight is None
    action = page.get_by_role("button", name="Mark passage")
    action.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="First line")).to_be_in_viewport()
    expect(action).to_be_focused()
    expect(page.get_by_role("button", name=CELL.label)).to_have_count(0)
