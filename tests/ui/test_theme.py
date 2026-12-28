from io import BytesIO
from urllib.parse import urlsplit

import panel as pn
import pytest
from panel.tests.util import serve_component
from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas

from panel_pdf import PDFViewer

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


@pytest.fixture(autouse=True)
def offline(page):
    errors = []
    page.context.route(
        "**/*",
        lambda route: route.continue_()
        if urlsplit(route.request.url).hostname == "127.0.0.1"
        else route.abort(),
    )
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        yield
    finally:
        pn.state.reset()
    assert not errors


def survey():
    pdf = BytesIO()
    canvas = Canvas(pdf, pagesize=(400, 440), invariant=True)
    for number in (1, 2, 3):
        canvas.setFont("Helvetica", 14)
        canvas.drawString(32, 240, f"Lagoon {number}")
        canvas.showPage()
    canvas.save()
    return pdf.getvalue()


def test_toolbar_follows_host_material_theme(page):
    viewer = PDFViewer(object=survey(), width=480)
    serve_component(page, pn.ui.Column(pn.ui.ThemeToggle(value=False), viewer))
    reader = page.locator(".pdf-reader")
    nav = reader.locator("nav")
    expect(reader.locator(".textLayer")).to_contain_text("Lagoon 1")
    expect(nav).to_have_css("background-color", "rgb(255, 255, 255)")
    expect(nav).to_have_css("color", "rgba(0, 0, 0, 0.87)")
    expect(nav).to_have_css("border-bottom-color", "rgba(0, 0, 0, 0.12)")
    expect(nav).to_have_css("font-family", "Roboto, Helvetica, Arial, sans-serif")
    expect(nav).to_have_css("font-size", "14px")
    expect(reader.locator(".pdf-page-controls output")).to_have_css("color", "rgba(0, 0, 0, 0.6)")
    thumbs = reader.get_by_role("button", name="Thumbnails")
    thumbs.click()
    expect(thumbs).to_have_css("color", "rgb(25, 118, 210)")

    page.get_by_role("button", name="Toggle theme").click()
    expect(nav).to_have_css("background-color", "rgb(18, 18, 18)")
    expect(nav).to_have_css("color", "rgb(255, 255, 255)")
    expect(nav).to_have_css("border-bottom-color", "rgba(255, 255, 255, 0.12)")
    expect(thumbs).to_have_css("color", "rgb(144, 202, 249)")
    expect(reader.locator(".pdf-page").first).to_have_css("background-color", "rgb(255, 255, 255)")


def _icon_metrics(reader):
    return reader.evaluate(
        """(reader, labels) => labels.map(label => {
            const button = reader.querySelector(`nav button[aria-label="${label}"]`)
            const box = button.getBoundingClientRect()
            const icons = button.querySelectorAll('svg.pdf-icon')
            const icon = icons[0]?.getBoundingClientRect()
            return {
                label,
                visible: box.width > 0 && !button.closest('[hidden]'),
                text: button.textContent.trim(),
                icons: icons.length,
                button: [Math.round(box.width), Math.round(box.height)],
                icon: icon && [Math.round(icon.width), Math.round(icon.height)],
            }
        })""",
        ICON_BUTTONS,
    )


@pytest.mark.parametrize("width", [320, 480, 900])
def test_toolbar_icons_share_one_set_and_size(page, width):
    serve_component(page, PDFViewer(object=survey(), width=width, height=420, search_query="Lagoon"))
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".pdf-find output")).to_have_text("1/3")
    metrics = [m for m in _icon_metrics(reader) if m["visible"]]
    assert {"Previous page", "Next page", "Previous match", "Next match"} <= {m["label"] for m in metrics}
    for m in metrics:
        assert m["text"] == "", m
        assert m["icons"] == 1, m
    assert len({tuple(m["button"]) for m in metrics}) == 1, metrics
    assert len({tuple(m["icon"]) for m in metrics}) == 1, metrics
    assert metrics[0]["icon"][0] >= 18


def test_frame_false_drops_outer_border_and_surface(page):
    viewer = PDFViewer(object=survey(), width=480, frame=False)
    serve_component(page, pn.ui.Paper(viewer))
    reader = page.locator(".pdf-reader")
    nav = reader.locator("nav")
    expect(reader.locator(".textLayer")).to_contain_text("Lagoon 1")
    expect(reader).to_have_css("border-top-width", "0px")
    expect(reader).to_have_css("border-radius", "0px")
    expect(nav).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    expect(nav).to_have_css("padding-left", "0px")
    expect(nav).to_have_css("border-bottom-width", "1px")

    viewer.frame = True
    expect(reader).to_have_css("border-top-width", "1px")
    expect(reader).to_have_css("border-radius", "4px")
    expect(nav).to_have_css("background-color", "rgb(255, 255, 255)")


def test_standalone_keeps_own_palette_and_frame(page):
    page.emulate_media(color_scheme="light")
    serve_component(page, PDFViewer(object=survey(), width=480))
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text("Lagoon 1")
    expect(reader).to_have_css("border-top-width", "1px")
    expect(reader).to_have_css("border-radius", "8px")
    expect(reader).to_have_css("border-top-color", "rgb(203, 213, 225)")
    expect(reader.locator("nav")).to_have_css("color", "rgb(35, 52, 75)")
