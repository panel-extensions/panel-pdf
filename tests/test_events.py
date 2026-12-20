import pytest
from panel.models.reactive_html import DOMEvent

from panel_pdf import Highlight, PDFViewer

BOX = (298, 336, 339, 355)
QUAD = [72.0, 274.0, 125.0, 274.0, 125.0, 298.0, 72.0, 298.0]
SELECTION = dict(page=1, text="South basin", quads=[QUAD], generation=0)


def received(viewer, name, detail):
    callbacks = []
    viewer.on_event(name, callbacks.append)
    viewer._process_event(DOMEvent(None, name, {"detail": detail}))
    return [event.data["detail"] for event in callbacks]


@pytest.fixture
def viewer():
    return PDFViewer(object=b"a", highlights=[Highlight("south", 8, bbox=BOX)])


@pytest.mark.parametrize("name", ["highlight_click", "highlight_hover"])
def test_highlight_event_from_current_region(viewer, name):
    assert received(viewer, name, dict(id="south", page=8, generation=0)) == [dict(id="south", page=8)]


@pytest.mark.parametrize("name", ["highlight_click", "highlight_hover"])
@pytest.mark.parametrize(
    "detail",
    [
        None,
        "south",
        dict(id="north", page=8, generation=0),
        dict(id="south", page=3, generation=0),
        dict(id="south", page=8, generation=1),
        dict(id="south", page=8),
        dict(id="south", page=8.0, generation=0),
        dict(id="south", page=True, generation=0),
        dict(id=["south"], page=8, generation=0),
        dict(id="south", page=8, generation=0, label="<b>South</b>"),
    ],
)
def test_ignore_forged_highlight_event(viewer, name, detail):
    assert not received(viewer, name, detail)


@pytest.mark.parametrize("name", ["highlight_click", "highlight_hover", "ocr_request", "text_select"])
@pytest.mark.parametrize("data", [None, "detail", [1, 2, 3]])
def test_ignore_event_without_detail_object(viewer, name, data):
    callbacks = []
    viewer.on_event(name, callbacks.append)
    viewer._process_event(DOMEvent(None, name, data))
    assert not callbacks


def test_ignore_highlight_event_after_regions_change(viewer):
    viewer.highlights = []
    assert not received(viewer, "highlight_click", dict(id="south", page=8, generation=0))


def test_text_selection():
    viewer = PDFViewer()
    quads = [QUAD] * 256
    detail = dict(SELECTION, text="x" * 4096, quads=quads)
    assert received(viewer, "text_select", detail) == [dict(page=1, text="x" * 4096, quads=quads)]
    # Selections are capped in UTF-16 code units, as in the browser.
    assert received(viewer, "text_select", dict(SELECTION, text="\U0001f426" * 2048))


@pytest.mark.parametrize(
    "change",
    [
        dict(page=0),
        dict(page=2**31),
        dict(page=1.0),
        dict(page=None),
        dict(text=""),
        dict(text="  \n"),
        dict(text=42),
        dict(text="x" * 4097),
        dict(text="\U0001f426" * 2049),
        dict(text="\ud800"),
        dict(quads=[]),
        dict(quads=QUAD),
        dict(quads=[QUAD] * 257),
        dict(quads=[QUAD[:6]]),
        dict(quads=[[0, 0, 1, 1, 1, 0, 0, 1]]),
        dict(quads=[[float("nan"), *QUAD[1:]]]),
        dict(quads=[["72", *QUAD[1:]]]),
        dict(extra="field"),
    ],
)
def test_ignore_malformed_text_selection(change):
    assert not received(PDFViewer(), "text_select", dict(SELECTION, **change))


def test_ignore_text_selection_without_fields():
    detail = dict(SELECTION)
    del detail["quads"]
    assert not received(PDFViewer(), "text_select", detail)


@pytest.mark.parametrize("page", [1, 2**31 - 1])
def test_ocr_request(page):
    assert received(PDFViewer(), "ocr_request", dict(page=page, generation=0)) == [
        dict(page=page, generation=0)
    ]


@pytest.mark.parametrize(
    "detail",
    [dict(page=2**31, generation=0), dict(page=10**100, generation=0), dict(page=1, generation=0, x=1)],
)
def test_ignore_out_of_range_ocr_request(detail):
    assert not received(PDFViewer(), "ocr_request", detail)


def test_client_can_only_target_known_regions(viewer):
    viewer.page = 2
    for target in ("missing", 123, ["south"]):
        viewer._process_events({"active_highlight": target})
        assert (viewer.active_highlight, viewer.page) == (None, 2)
    viewer._process_events({"active_highlight": "south"})
    assert (viewer.active_highlight, viewer.page) == ("south", 8)
    viewer._process_events({"active_highlight": None})
    assert viewer.active_highlight is None


def test_client_cannot_change_server_owned_parameters(viewer):
    viewer._process_events(
        {
            "document_generation": 5,
            "object": "/other.pdf",
            "highlights": [],
            "ocr_text_layers": {1: {"generation": 0, "words": []}},
            "page": 3,
        }
    )
    assert (viewer.document_generation, viewer.object, viewer.page) == (0, b"a", 3)
    assert viewer.ocr_text_layers == {}
    assert [h.id for h in viewer.highlights] == ["south"]
