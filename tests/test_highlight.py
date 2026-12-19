import math

import pytest

from panel_pdf import Highlight, PDFViewer

BOX = (-5, 6, 12, 14)
QUAD = (-5, 6, 10, 7, 12, 14, -4, 13)


@pytest.mark.parametrize(
    "geometry",
    [
        {},
        {"bbox": BOX, "quads": [QUAD]},
        {"bbox": [0, 0, 1]},
        {"bbox": [0, 0, 0, 1]},
        {"bbox": [0, 1, 2, -1]},
        {"bbox": [False, 1, 2, 3]},
        {"bbox": [0, 1, math.inf, 3]},
        {"bbox": [0, 1, 2, math.nan]},
        {"quads": []},
        {"quads": [QUAD, BOX]},
        {"quads": [[0, 0, 1, 0, 1, 1, 0, -math.inf]]},
        {"quads": [[0, 0, 1, 0, 1, 1, 0, 0]]},
        {"quads": [[0, 0, 1, 1, 1, 0, 0, 1]]},
    ],
)
def test_reject_ambiguous_or_malformed_geometry(geometry):
    with pytest.raises(ValueError):
        Highlight("cell", 1, **geometry)


@pytest.mark.parametrize(
    "invalid",
    [
        {"id": " "},
        {"id": 1},
        {"page": 0},
        {"page": True},
        {"page": 1.5},
        {"opacity": math.nan},
        {"opacity": -0.1},
        {"opacity": 1.1},
        {"color": "url(https://example.invalid)"},
        {"label": 1},
    ],
)
def test_invalid_highlight(invalid):
    with pytest.raises(ValueError):
        Highlight(**{"id": "cell", "page": 1, "bbox": BOX, **invalid})


def test_geometry_is_a_snapshot():
    box = list(BOX)
    quads = [list(QUAD), list(reversed(QUAD))]
    first = Highlight("first", 1, bbox=box)
    second = Highlight("second", 8, quads=quads, color="gold")
    box[0] = quads[0][0] = math.nan
    assert first.bbox == BOX
    assert second.quads[0] == QUAD


def test_known_ids_and_replacement():
    first = Highlight("first", 1, bbox=BOX)
    second = Highlight("second", 8, quads=[QUAD])
    with pytest.raises(ValueError, match="Unknown"):
        PDFViewer(active_highlight="other", highlights=[first])
    viewer = PDFViewer(object="a.pdf", active_highlight="second", highlights=[first, second])
    assert viewer.page == 8
    with pytest.raises(ValueError, match="unique"):
        viewer.highlights = [first, first]
    with pytest.raises(ValueError, match="Unknown"):
        viewer.active_highlight = "missing"
    with pytest.raises(ValueError, match="Unknown"):
        viewer.scroll_to_highlight("missing")
    assert viewer.active_highlight == "second"
    viewer.highlights = [first]
    assert viewer.active_highlight is None
    viewer.search_query = "28.4"
    viewer.scroll_to_highlight("first")
    assert (viewer.page, viewer.active_highlight, viewer.search_query) == (1, "first", "")
    viewer.object = "b.pdf"
    assert viewer.active_highlight is None
    assert not viewer.highlights
