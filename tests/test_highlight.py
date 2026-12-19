import math
from collections import UserList
from fractions import Fraction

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
        {"bbox": b"0123"},
        {"bbox": [0, 0, 10**400, 1]},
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
        {"quads": [[0, 0, 4, 0, 1, 1, 0, 4]]},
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
        {"opacity": True},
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
    box = UserList(map(Fraction, BOX))
    clockwise = (-4, 13, 12, 14, 10, 7, -5, 6)
    quads = UserList([UserList(QUAD), clockwise])
    first = Highlight("first", 1, bbox=box)
    second = Highlight("second", 8, quads=quads, color="gold")
    box[0] = quads[0][0] = math.nan
    assert first.bbox == BOX
    assert second.quads == (QUAD, clockwise)


def test_blank_label_uses_id():
    assert Highlight("cell", 1, bbox=BOX, label="   ")._to_model()["label"] == "cell"


def test_known_ids_and_replacement():
    first = Highlight("first", 1, bbox=BOX)
    second = Highlight("second", 8, quads=[QUAD])
    with pytest.raises(ValueError, match="Unknown"):
        PDFViewer(active_highlight="other", highlights=[first])
    viewer = PDFViewer(object="a.pdf", active_highlight="second", highlights=[first, second])
    assert viewer.page == 8
    with pytest.raises(ValueError, match="unique"):
        viewer.highlights = [first, first]
    viewer.param.update(page=2, search_query="28.4")
    with pytest.raises(ValueError, match="Unknown"):
        viewer.active_highlight = "missing"
    with pytest.raises(ValueError, match="Unknown"):
        viewer.scroll_to_highlight("missing")
    with pytest.raises(ValueError, match="Expected a highlight ID"):
        viewer.scroll_to_highlight(None)
    assert (viewer.active_highlight, viewer.page, viewer.search_query) == ("second", 2, "28.4")
    viewer.highlights = [first]
    assert viewer.active_highlight is None
    viewer.scroll_to_highlight("first")
    assert (viewer.page, viewer.active_highlight, viewer.search_query) == (1, "first", "")
    viewer.object = "b.pdf"
    assert viewer.active_highlight is None
    assert not viewer.highlights


@pytest.mark.parametrize("new_page", [3, 8])
def test_replacement_keeps_explicit_target_even_when_id_and_geometry_are_reused(new_page):
    old = Highlight("cell", 8, bbox=BOX)
    new = Highlight("cell", new_page, bbox=BOX)
    viewer = PDFViewer(object=b"a", highlights=[old], active_highlight="cell")
    viewer.param.update(page=2, search_query="28.4")
    viewer.param.update(object=b"b", highlights=[new], active_highlight="cell")
    assert viewer.highlights == [new]
    assert (viewer.active_highlight, viewer.page, viewer.search_query) == ("cell", new_page, "")
    viewer.param.update(object=b"c", highlights=[new])
    assert viewer.highlights == [new]
    assert viewer.active_highlight is None


@pytest.mark.parametrize("active", [None, "cell"])
def test_replacement_rejects_old_target_without_navigating(active):
    viewer = PDFViewer(object=b"a", highlights=[Highlight("cell", 8, bbox=BOX)], active_highlight=active)
    viewer.param.update(page=2, search_query="28.4")
    pages = []
    viewer.param.watch(lambda event: pages.append(event.new), "page")
    with pytest.raises(ValueError, match="Unknown highlight ID"):
        viewer.param.update(object=b"b", active_highlight="cell")
    assert not pages
    assert (viewer.object, viewer.highlights, viewer.active_highlight) == (b"b", [], None)
    assert (viewer.page, viewer.search_query) == (2, "28.4")


def test_target_validated_against_final_highlights():
    viewer = PDFViewer(highlights=[Highlight("first", 8, bbox=BOX)], active_highlight="first")
    viewer.param.update(active_highlight="second", highlights=[Highlight("second", 3, bbox=BOX)])
    assert (viewer.active_highlight, viewer.page) == ("second", 3)
    with pytest.raises(ValueError, match="Unknown highlight ID"):
        viewer.param.update(highlights=[], active_highlight="second")
    assert viewer.active_highlight is None


def test_follow_active_highlight_only_when_it_moves_pages():
    cell = Highlight("cell", 8, bbox=BOX)
    viewer = PDFViewer(highlights=[cell], active_highlight="cell")
    viewer.search_query = "28.4"
    viewer.highlights = [cell, Highlight("other", 8, bbox=BOX)]
    assert viewer.search_query == "28.4"
    viewer.highlights = [Highlight("cell", 3, bbox=BOX)]
    assert (viewer.active_highlight, viewer.page, viewer.search_query) == ("cell", 3, "")
