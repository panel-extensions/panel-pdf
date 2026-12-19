from io import BytesIO
from urllib.parse import urlparse

import panel as pn
import pytest
from panel.tests.util import serve_component, wait_until
from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas

from panel_pdf import PDFViewer


@pytest.fixture
def report():
    pdf = BytesIO()
    canvas = Canvas(pdf, pagesize=(400, 440), invariant=True)
    for number, (title, bars) in enumerate(
        [("Spring counts", [95, 140, 180]), ("Autumn counts", [168, 110, 75])], 1
    ):
        canvas.setFillColorRGB(0.06, 0.21, 0.36)
        canvas.setFont("Helvetica-Bold", 11)
        canvas.drawString(32, 392, f"ESTUARY SURVEY     /     0{number}")
        canvas.setFont("Helvetica-Bold", 28)
        canvas.drawString(32, 338, title)
        canvas.setFont("Helvetica", 14)
        canvas.drawString(32, 304, "Waterbirds observed by habitat")
        for i, (name, count) in enumerate(zip(["Marsh", "Lagoon", "Inlet"], bars, strict=True)):
            y = 240 - i * 48
            canvas.drawString(32, y, name)
            canvas.setFillColorRGB(0.05, 0.48, 0.50)
            canvas.rect(104, y - 4, count, 18, fill=1, stroke=0)
            canvas.setFillColorRGB(0.06, 0.21, 0.36)
            canvas.drawString(116 + count, y, str(count))
        canvas.drawString(32, 48, "Survey notes")
        canvas.linkURL("https://example.invalid/notes", [30, 44, 125, 64])
        canvas.showPage()
    canvas.save()
    return pdf.getvalue()


@pytest.fixture(autouse=True)
def offline(page):
    external = []
    errors = []

    def local_only(route):
        if urlparse(route.request.url).hostname != "127.0.0.1":
            external.append(route.request.url)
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


def test_two_viewers_offline(page, report, tmp_path, output_path):
    (tmp_path / "report.pdf").write_bytes(report)
    left = PDFViewer(object=report, width=480)
    right = PDFViewer(object="/docs/report.pdf", page=2, width=480)
    msgs, _ = serve_component(page, pn.ui.Row(left, right), static_dirs={"docs": str(tmp_path)})
    viewers = page.locator(".pdf-reader")
    first, second = viewers.first, viewers.last
    expect(first.locator(".textLayer")).to_contain_text("Spring counts")
    expect(second.locator(".textLayer")).to_contain_text("Autumn counts")
    assert len(page.workers) == 2
    assert all(w.url.endswith("/pdf.worker.js") for w in page.workers)
    wait_until(lambda: any("document idle" in m.text.lower() for m in msgs), page)
    expect(page.locator(".pdf-reader a")).to_have_count(0)
    title = first.get_by_text("Spring counts")
    title.dblclick(position={"x": 12, "y": 12})
    assert page.evaluate("document.getSelection().toString().trim()") == "Spring"
    first.get_by_text("Survey notes").click()
    assert len(page.context.pages) == 1
    first.screenshot(path=f"{output_path}/offline.png")
    page.screenshot(path=f"{output_path}/two-viewers.png", clip={"x": 0, "y": 0, "width": 990, "height": 620})
    first.get_by_role("button", name="Next page").click()
    expect(first.locator(".textLayer")).to_contain_text("Autumn counts")
    wait_until(lambda: left.page == 2, page)
    second.get_by_role("button", name="Previous page").click()
    wait_until(lambda: right.page == 1, page)
    assert left.page == 2
    expect(first.get_by_role("button", name="Next page")).to_be_disabled()
    expect(second.locator(".textLayer")).to_contain_text("Spring counts")
    expect(second.get_by_role("button", name="Previous page")).to_be_disabled()
    assert not [m.text for m in msgs if m.type == "error"]


def test_empty_document(page):
    pdf = BytesIO()
    Canvas(pdf).save()
    viewer = PDFViewer(object=pdf.getvalue())
    msgs, _ = serve_component(page, viewer)
    expect(page.get_by_text("Could not open PDF")).to_be_visible()
    wait_until(lambda: not page.workers, page)
    assert viewer.page == 1
    assert not [m.text for m in msgs if m.type == "error"]


def test_rotated_page(page):
    pdf = BytesIO()
    canvas = Canvas(pdf, pagesize=(400, 440))
    canvas.setPageRotation(90)
    canvas.setFont("Helvetica", 28)
    canvas.drawString(32, 338, "Rotated title")
    canvas.save()
    serve_component(page, PDFViewer(object=pdf.getvalue(), width=480))
    title = page.get_by_text("Rotated title")
    box = title.bounding_box(timeout=5000)
    assert box["height"] > box["width"]
    title.dblclick(position={"x": 12, "y": 12})
    assert page.evaluate("document.getSelection().toString().trim()") == "Rotated"


def test_reject_redirect(page, report, tmp_path):
    (tmp_path / "report.pdf").write_bytes(report)
    page.route(
        "**/redirect.pdf", lambda route: route.fulfill(status=302, headers={"Location": "/docs/report.pdf"})
    )
    with page.expect_request("**/redirect.pdf"):
        serve_component(page, PDFViewer(object="/redirect.pdf"), static_dirs={"docs": str(tmp_path)})
    expect(page.get_by_text("Could not open PDF")).to_be_visible()
    assert not page.workers


def test_browser_validation(page, report):
    """Exercise the browser guards independently of Python parameter validation."""
    serve_component(page, PDFViewer(object=report, page=2))
    layer = page.locator(".textLayer")
    expect(layer).to_contain_text("Autumn counts")
    page.evaluate("""() => {
        const data = Bokeh.documents[0].roots()[0].data
        data.syncable = false
        data.page = 0
    }""")
    expect(layer).to_contain_text("Spring counts")
    page.evaluate("""() => {
        const data = Bokeh.documents[0].roots()[0].data
        data.object = URL.createObjectURL(new Blob([data.object], {type: 'application/pdf'}))
    }""")
    expect(page.get_by_text("Could not open PDF")).to_be_visible()
    page.evaluate("URL.revokeObjectURL(Bokeh.documents[0].roots()[0].data.object)")


def test_replace_and_remove(page, report):
    viewer = PDFViewer(object=report)
    replace = pn.ui.Button(label="Replace")
    remove = pn.ui.Button(label="Remove")
    go = pn.ui.Button(label="Go to last")
    app = pn.ui.Column(pn.ui.Row(replace, remove, go), viewer, width=500)
    sources = iter([b"bad PDF", report, "https://example.invalid/file.pdf", report, None, report])
    replace.on_click(lambda _: setattr(viewer, "object", next(sources)))
    remove.on_click(lambda _: app.pop(1))
    go.on_click(lambda _: setattr(viewer, "page", 99))
    serve_component(page, app)
    layer = page.locator(".textLayer")
    expect(layer).to_contain_text("Spring counts")
    page.get_by_text("Go to last").click()
    expect(layer).to_contain_text("Autumn counts")
    wait_until(lambda: viewer.page == 2, page)
    ready, failed = "Autumn counts", "Could not open PDF"
    for message in [failed, ready, failed, ready, "No PDF", ready]:
        page.get_by_text("Replace").click()
        expect(page.get_by_text(message)).to_be_visible()
        wait_until(lambda expected=int(message == ready): len(page.workers) == expected, page)
    page.get_by_text("Remove").click()
    expect(layer).to_have_count(0)
    wait_until(lambda: not page.workers, page)


def test_replace_during_fetch(page, report):
    viewer = PDFViewer(object="/pending.pdf", width=450)
    change = pn.ui.Button(label="Load report")
    change.on_click(lambda _: setattr(viewer, "object", report))
    pending = []
    page.route("**/pending.pdf", pending.append)
    serve_component(page, pn.ui.Column(change, viewer))
    wait_until(lambda: bool(pending), page)
    with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith("pending.pdf")):
        page.get_by_text("Load report").click()
    expect(page.locator(".textLayer")).to_contain_text("Spring counts")
    assert len(page.workers) == 1
