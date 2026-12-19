from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import panel as pn
import pytest
from panel.models.reactive_html import DOMEvent
from panel.tests.util import serve_component, wait_until
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import expect
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfdoc import PDFArray
from reportlab.pdfgen.canvas import Canvas

import panel_pdf
from panel_pdf import Highlight, PDFViewer

SOUTH = dict(text="South", quad=(72, 298, 125, 298, 125, 274, 72, 274), confidence=0.97)
BASIN = dict(text="basin", quad=(132, 298, 180, 298, 180, 274, 132, 274), confidence=0.89)
WORDS = [SOUTH, BASIN]
MARKUP = '<img src="missing" onerror="alert(1)">'


def layers(page=1, generation=0, words=WORDS):
    return {page: dict(generation=generation, words=words)}


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        layers(0),
        layers(True),
        layers(generation=-1),
        layers(generation=False),
        {i: layers()[1] for i in range(1, 10)},
        {1: {"words": WORDS}},
        layers(words="not a list"),
        layers(generation=5, words="not a list"),
        layers(generation=5, words=[dict(SOUTH, text="")]),
        {**layers(generation=5), **layers(2, words=[{}])},
        {**layers(words=[SOUTH] * 4096), **layers(2)},
        {**layers(words=[dict(SOUTH, text="X" * 256)] * 256), **layers(2)},
    ],
)
def test_invalid_layers(invalid):
    with pytest.raises(ValueError):
        PDFViewer(ocr_text_layers=invalid)


@pytest.mark.parametrize(
    "change",
    [
        dict(text=""),
        dict(text="x" * 257),
        dict(text="   "),
        dict(text="a\0b"),
        dict(text="a\x01b"),
        dict(text="a\nb"),
        dict(text="a\rb"),
        dict(text="a\x7fb"),
        dict(text=123),
        dict(text="\ud800"),
        dict(quad=[0, 0, 1, 0, 1, 1, 0, 1]),
        dict(quad=[0] * 8),
        dict(quad=[float("inf"), *SOUTH["quad"][1:]]),
        dict(quad=[1, 2, 3, 4]),
        dict(confidence=True),
        dict(confidence=-0.1),
        dict(confidence=float("nan")),
        dict(confidence=1.1),
        dict(html="unrecognized"),
    ],
)
def test_invalid_word_does_not_replace_layer(change):
    viewer = PDFViewer(ocr_text_layers=layers())
    with pytest.raises(ValueError):
        viewer.ocr_text_layers = layers(words=[dict(SOUTH, **change)])
    assert viewer.ocr_text_layers == layers()


def test_document_generation_is_read_only():
    viewer = PDFViewer()
    with pytest.raises(TypeError, match="document_generation"):
        viewer.document_generation = 1


def test_serialize_pending_layers():
    viewer = PDFViewer(ocr_text_layers=layers())
    pending = layers(2, words=[])
    props = viewer._process_param_change({"ocr_text_layers": pending})
    assert props["ocr_text_layers"] == {"2": pending[2]}


@pytest.mark.parametrize("name", ["ocr_request", "text_select"])
@pytest.mark.parametrize("generation", [False, 0.0])
def test_ignore_non_integer_generation(name, generation):
    viewer = PDFViewer()
    callbacks = []
    viewer.on_event(name, callbacks.append)
    viewer._process_event(DOMEvent(None, name, {"detail": {"page": 1, "generation": generation}}))
    assert not callbacks


@pytest.mark.parametrize("page_number", [None, True, 1.0, 0, -1])
def test_ignore_invalid_request_page(page_number):
    viewer = PDFViewer()
    callbacks = []
    viewer.on_event("ocr_request", callbacks.append)
    viewer._process_event(DOMEvent(None, "ocr_request", {"detail": {"page": page_number, "generation": 0}}))
    assert not callbacks


def test_old_replies_and_events_do_not_reach_replacement():
    words = [dict(SOUTH)]
    viewer = PDFViewer(object=b"a", ocr_text_layers=layers(words=words))
    words[0]["text"] = "changed"
    assert viewer.ocr_text_layers[1]["words"] == [SOUTH]
    callbacks = []
    for name in ("ocr_request", "text_select"):
        viewer.on_event(name, callbacks.append)
    viewer.object = b"b"
    assert not viewer.ocr_text_layers
    viewer.object = b"a"
    assert viewer.document_generation == 2
    current = layers(generation=2, words=[BASIN])
    viewer.ocr_text_layers = current
    viewer.ocr_text_layers = layers()
    assert viewer.ocr_text_layers == current
    viewer.ocr_text_layers = {**layers(1, generation=2), **layers(2)}
    assert viewer.ocr_text_layers == current
    for name in ("ocr_request", "text_select"):
        viewer._process_event(DOMEvent(None, name, {"detail": {"page": 1, "generation": 0}}))
    assert not callbacks


@pytest.fixture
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
        yield page
    finally:
        pn.state.reset()
    assert not errors


@pytest.fixture(scope="module")
def survey():
    """Two raster pages around a native page, with a shifted crop and intrinsic rotation."""
    data = BytesIO()
    canvas = Canvas(data, pagesize=(480, 584), cropBox=(24, 36, 456, 548), invariant=True)
    fonts = next((Path(panel_pdf.__file__).parent / "dist").glob("*/standard_fonts"))
    image = Image.new("RGB", (432 * 3, 512 * 3), "#fffef9")
    draw = ImageDraw.Draw(image)

    def label(x, y, text, size, face="Regular", color="#1d354a"):
        font = ImageFont.truetype(str(fonts / f"Arimo-{face}.ttf"), size * 3)
        draw.text((3 * x, 3 * y), text, fill=color, font=font, anchor="ls")

    draw.rectangle((144, 156, 258, 171), fill="#17706e")
    label(48, 86, "FIELD NOTES     /     ESTUARY SURVEY", 12, "Bold", "#17706e")
    label(48, 130, "Water temperature", 30, "Bold")
    label(48, 180, "Sampling site", 13, "Bold")
    label(276, 180, "Reading", 13, "Bold")
    for index, (site, value) in enumerate([("North", "27.6"), ("South", "28.4"), ("East", "27.9")]):
        y = 222 + 48 * index
        draw.line((144, 3 * (y - 31), 1152, 3 * (y - 31)), fill="#adbfca", width=3)
        label(48, y, site, 20)
        label(108, y, "basin", 20)
        label(276, y, f"{value} °C", 20)
    label(48, 392, "Readings taken at high tide.", 14)
    label(48, 460, "STATION 08     /     12 AUG", 12, "Bold", "#17706e")
    for number in range(1, 4):
        if number == 2:
            canvas.drawString(72, 278, "Native text")
        else:
            canvas.drawImage(ImageReader(image), 24, 36, 432, 512)
        canvas.showPage()
        pdf_page = canvas._doc.Pages.pages[-1]
        # ReportLab otherwise swaps the media dimensions and clips the crop.
        pdf_page.MediaBox = PDFArray([0, 0, 480, 584])
        pdf_page.Rotate = 90
    canvas.save()
    return data.getvalue()


def test_select_rotated_scan_and_click_highlight(offline, survey, output_path):
    page = offline
    reading = Highlight("reading", 1, bbox=(297, 274, 373, 298))
    site = Highlight("site", 1, bbox=(72, 274, 180, 298), color="teal", opacity=0.18)
    viewer = PDFViewer(object=survey, width=740, height=690, highlights=[reading, site])
    requests, selections, clicks = [], [], []

    def supply_words(event):
        request = event.data["detail"]
        requests.append(request)
        viewer.ocr_text_layers = layers(**request)

    def mark(event):
        detail = event.data["detail"]
        selections.append(detail)
        viewer.highlights = [reading, Highlight("selection", detail["page"], quads=detail["quads"])]

    viewer.on_event("ocr_request", supply_words)
    viewer.on_event("text_select", mark)
    viewer.on_event("highlight_click", lambda event: clicks.append(event.data["detail"]))
    serve_component(page, viewer)
    reader = page.locator(".pdf-reader")
    first = reader.get_by_text("South", exact=True)
    last = reader.get_by_text("basin", exact=True)
    expect(first).to_be_visible()
    first.click()
    wait_until(lambda: clicks == [{"page": 1, "id": "site"}], page)
    a, b = first.bounding_box(), last.bounding_box()
    page.mouse.move(a["x"] + a["width"] / 2, a["y"] + 1)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] - 1, steps=20)
    page.mouse.up()
    wait_until(lambda: len(selections) == 1, page)
    detail = selections[0]
    assert detail.keys() == {"text", "page", "quads"}
    assert detail["text"] == "South basin"
    assert detail["page"] == 1
    assert len(clicks) == 1
    assert len(detail["quads"]) == 2
    for quad, word in zip(detail["quads"], WORDS, strict=True):
        assert sorted(quad[::2]) == pytest.approx(sorted(word["quad"][::2]), abs=2)
        assert sorted(quad[1::2]) == pytest.approx(sorted(word["quad"][1::2]), abs=2)
    expect(reader.get_by_role("button", name="selection").locator("polygon")).to_have_count(2)
    copied = reader.locator(".textLayer").evaluate("""el => {
        const clipboardData = new DataTransfer()
        el.dispatchEvent(new ClipboardEvent('copy', {clipboardData, cancelable: true}))
        return clipboardData.getData('text/plain')
    }""")
    assert copied == "South basin"
    reader.screenshot(path=f"{output_path}/rotated-ocr.png")
    for action, width, height in [("Zoom in", 24, 53), ("Rotate clockwise", 53, 24)]:
        previous = first.element_handle()
        reader.get_by_role("button", name=action).click()
        previous.wait_for_element_state("hidden")
        expect(first).to_be_visible()
        box = first.bounding_box()
        paper = reader.locator(".pdf-page").bounding_box()
        scale = paper["width"] / (512 if action == "Zoom in" else 432)
        assert box["width"] == pytest.approx(width * scale, abs=1)
        assert box["height"] == pytest.approx(height * scale, abs=1)
        polygon = reader.get_by_role("button", name="selection").locator("polygon").first
        assert polygon.bounding_box() == pytest.approx(box, abs=2)
    assert requests == [{"page": 1, "generation": 0}]


def test_empty_layer_suppresses_request(offline, survey):
    page = offline
    viewer = PDFViewer(object=survey, ocr_text_layers=layers(words=[]))
    requests = []
    viewer.on_event("ocr_request", lambda event: requests.append(event.data["detail"]))
    serve_component(page, viewer)
    expect(page.locator(".textLayer")).to_have_text("")
    page.get_by_role("button", name="Next page").click()
    expect(page.locator(".textLayer")).to_have_text("Native text")
    page.get_by_role("button", name="Next page").click()
    wait_until(lambda: any(request["page"] == 3 for request in requests), page)
    assert requests == [{"page": 3, "generation": 0}]


def test_unmeasurable_words_are_skipped(offline, survey):
    page = offline
    words = [SOUTH, dict(SOUTH, text="\u200b")]
    for size in (1e-150, 1e154):
        words.append(dict(SOUTH, quad=(0, size, size, size, size, 0, 0, 0)))
    viewer = PDFViewer(object=survey, width=900, ocr_text_layers=layers(words=[*words, BASIN]))
    serve_component(page, viewer)
    layer = page.locator(".pdf-ocr")
    expect(layer).to_be_visible()
    assert layer.locator("span").all_text_contents() == ["South", "basin"]
    assert layer.text_content() == "South basin"


def test_words_align_with_highlight_in_scaled_viewer(offline, survey):
    page = offline
    site = Highlight("site", 1, quads=[SOUTH["quad"]])
    viewer = PDFViewer(
        object=survey,
        width=700,
        ocr_text_layers=layers(),
        highlights=[site],
        styles={"transform": "scale(0.6, 0.8)", "transform-origin": "top left"},
    )
    serve_component(page, viewer)
    word = page.get_by_text("South", exact=True)
    expect(word).to_be_visible()
    polygon = page.get_by_role("button", name="site").locator("polygon")
    assert word.bounding_box() == pytest.approx(polygon.bounding_box(), abs=1)


def test_recycle_and_ignore_native_text(offline, survey):
    page = offline
    injected = dict(SOUTH, text=MARKUP)
    viewer = PDFViewer(object=survey, ocr_text_layers={**layers(words=[injected]), **layers(2)})
    requests = []
    viewer.on_event("ocr_request", lambda event: requests.append(event.data["detail"]))
    serve_component(page, viewer)
    text = page.locator(".textLayer")
    expect(text).to_have_text(MARKUP)
    expect(text.locator("img")).to_have_count(0)
    page.get_by_role("button", name="Thumbnails").click()
    expect(page.locator("aside canvas").first).to_be_visible()
    page.get_by_role("button", name="Next page").click()
    expect(text).to_have_text("Native text")
    expect(page.get_by_text(MARKUP)).to_have_count(0)
    page.get_by_role("button", name="Next page").click()
    wait_until(lambda: bool(requests), page)
    assert requests == [{"page": 3, "generation": 0}]
    expect(text).to_have_text("")
    page.get_by_role("button", name="Show page 1").click()
    expect(text).to_have_text(MARKUP)


def test_hidden_and_replaced_layers_release_selection(offline, survey):
    page = offline
    viewer = PDFViewer(object=survey, ocr_text_layers=layers(), width=700)
    requests, selections = [], []
    viewer.on_event("ocr_request", lambda event: requests.append(event.data["detail"]))
    viewer.on_event("text_select", lambda event: selections.append(event.data["detail"]))
    toggle = pn.ui.Button(label="Toggle viewer")
    toggle.on_click(lambda _: setattr(viewer, "visible", not viewer.visible))
    replace = pn.ui.Button(label="Replace")
    replace.on_click(lambda _: setattr(viewer, "object", survey + b"\n"))
    serve_component(page, pn.ui.Column(pn.ui.Row(toggle, replace), viewer))
    first = page.get_by_text("South", exact=True)
    expect(first).to_be_visible()
    page.get_by_text("Toggle viewer").click()
    expect(first).to_have_count(0)
    page.get_by_text("Toggle viewer").click()
    first.dblclick()
    wait_until(lambda: bool(selections), page)
    assert selections[0]["text"] == "South"
    page.get_by_role("button", name="Replace").click()
    wait_until(lambda: bool(requests), page)
    assert requests == [{"page": 1, "generation": 1}]
    expect(page.locator(".textLayer")).to_have_text("")
    assert page.evaluate("document.getSelection().toString()") == ""
    assert not viewer.ocr_text_layers
    assert len(selections) == 1


def test_replace_document_during_request(offline, survey):
    page = offline
    viewer = PDFViewer(object=survey, ocr_text_layers=layers())
    requests = []
    viewer.on_event("ocr_request", lambda event: requests.append(event.data["detail"]))
    replace = pn.ui.Button(label="New survey")
    replace.on_click(lambda _: setattr(viewer, "object", survey + b"\n"))
    late = pn.ui.Button(label="Late reply")

    def supply_late_reply(_):
        viewer.ocr_text_layers = layers(**requests[0])
        viewer.highlights = [Highlight("acknowledged", 3, bbox=(72, 274, 180, 298))]

    late.on_click(supply_late_reply)
    current = pn.ui.Button(label="Current reply")
    current.on_click(lambda _: setattr(viewer, "ocr_text_layers", layers(**requests[-1], words=[BASIN])))
    serve_component(page, pn.ui.Column(pn.ui.Row(replace, late, current), viewer))
    expect(page.get_by_text("South", exact=True)).to_be_visible()
    for _ in range(2):
        page.get_by_role("button", name="Next page").click()
    wait_until(lambda: len(requests) == 1, page)
    page.get_by_role("button", name="New survey").click()
    wait_until(lambda: len(requests) == 2, page)
    assert requests == [{"page": 3, "generation": 0}, {"page": 3, "generation": 1}]
    assert not viewer.ocr_text_layers
    page.get_by_role("button", name="Late reply").click()
    expect(page.get_by_role("button", name="acknowledged")).to_be_attached()
    expect(page.locator(".textLayer")).to_have_text("")
    page.get_by_role("button", name="Current reply").click()
    expect(page.locator(".textLayer")).to_have_text("basin")
    page.get_by_role("button", name="Previous page").click()
    expect(page.locator(".textLayer")).to_have_text("Native text")
    page.get_by_role("button", name="Previous page").click()
    wait_until(lambda: len(requests) == 3, page)
    assert requests[-1] == {"page": 1, "generation": 1}
    expect(page.locator(".textLayer")).to_have_text("")
