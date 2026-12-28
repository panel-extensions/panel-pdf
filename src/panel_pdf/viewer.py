# pyright: reportAssignmentType=false
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from io import BytesIO
from math import isfinite
from numbers import Real
from pathlib import Path
from urllib.parse import urlsplit

import param
from bokeh.core.enums import NamedColor
from bokeh.embed.bundle import extension_dirs
from panel import config
from panel.custom import JSComponent
from panel.models.reactive_html import DOMEvent
from pyviz_comms import Comm

_DIST = Path(__file__).parent / "dist"
_MAX_BYTES = 8 * 1024**2
extension_dirs["panel-pdf"] = _DIST


@cache
def _inline_assets():
    files = {}
    for path in _DIST.glob("*/**/*"):
        if not path.is_file():
            continue
        if path.name.startswith("LICENSE"):
            files[path.relative_to(_DIST).as_posix()] = path.read_text(encoding="utf-8")
        else:
            files[path.name] = path.read_bytes()
    return files, (_DIST / "viewer.css").read_text(encoding="utf-8")


def _coordinates(values, size):
    error = f"Expected {size} finite PDF coordinates."
    if (
        not isinstance(values, Sequence)
        or isinstance(values, (str, bytes, bytearray))
        or len(values) != size
        or not all(isinstance(v, Real) and not isinstance(v, bool) for v in values)
    ):
        raise ValueError(error)
    try:
        coordinates = tuple(map(float, values))
    except OverflowError as exc:
        raise ValueError(error) from exc
    if not all(map(isfinite, coordinates)):
        raise ValueError(error)
    return coordinates


def _quad(values):
    quad = _coordinates(values, 8)
    # Successive edges must turn in the same direction around the perimeter.
    points = list(zip(quad[::2], quad[1::2], strict=True))
    turns = []
    for i, (x, y) in enumerate(points):
        x1, y1 = points[i - 1]
        x2, y2 = points[(i + 1) % 4]
        turns.append((x - x1) * (y2 - y) - (y - y1) * (x2 - x))
    if not all(map(isfinite, turns)) or not (min(turns) > 0 or max(turns) < 0):
        raise ValueError("Expected four corners in perimeter order around a convex quad.")
    return quad


def _ocr_word(word):
    if not isinstance(word, dict) or word.keys() != {"text", "quad", "confidence"}:
        raise ValueError("Expected an OCR word with text, quad and confidence.")
    text, confidence = word["text"], word["confidence"]
    if (
        not isinstance(text, str)
        or not 1 <= len(text) <= 256
        or not text.strip()
        or re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", text)
    ):
        raise ValueError("Expected 1 to 256 characters of OCR text per word.")
    if type(confidence) not in (int, float) or not 0 <= confidence <= 1:
        raise ValueError("Expected OCR confidence between 0 and 1.")
    quad = _quad(word["quad"])
    x, y, right, top, _, _, left, bottom = quad
    if (right - x) * (bottom - y) >= (top - y) * (left - x):
        raise ValueError("Expected OCR corners clockwise from the top left.")
    return dict(text=text, quad=quad, confidence=confidence)


_EVENT_FIELDS = {
    "highlight_click": {"id", "page", "generation"},
    "highlight_hover": {"id", "page", "generation"},
    "ocr_request": {"page", "generation"},
    "text_select": {"page", "text", "quads", "generation"},
}


def _event_detail(name, detail, generation):
    """Return the detail of a browser event, or None if it is malformed or stale."""
    if not isinstance(detail, dict) or detail.keys() != _EVENT_FIELDS[name]:
        return None
    if type(detail["generation"]) is not int or detail["generation"] != generation:
        return None
    page = detail["page"]
    if type(page) is not int or not 1 <= page <= 2**31 - 1:
        return None
    if name == "ocr_request":
        return dict(detail)
    if name != "text_select":
        if not isinstance(detail["id"], str):
            return None
        return dict(id=detail["id"], page=page)
    # The browser caps selections in UTF-16 code units and replaces lone surrogates.
    text, quads = detail["text"], detail["quads"]
    if (
        not isinstance(text, str)
        or len(text) > 4096
        or not text.strip()
        or len(text.encode("utf-16-le", "surrogatepass")) > 8192
        or re.search(r"[\ud800-\udfff]", text)
        or not isinstance(quads, list)
        or not 1 <= len(quads) <= 256
    ):
        return None
    try:
        checked = [list(_quad(q)) for q in quads]
    except ValueError:
        return None
    # Generation is internal. Callbacks see the documented page, text and quads.
    return dict(page=page, text=text, quads=checked)


class _PDFSource(param.Parameter):
    def __set__(self, obj, val):
        # Snapshot trusted Python inputs before they reach the synchronized model.
        if isinstance(val, Path):
            if not val.is_file():
                raise ValueError("Expected a regular PDF file.")
            with val.open("rb") as stream:
                val = stream.read(_MAX_BYTES + 1)
        elif isinstance(val, BytesIO):
            with val.getbuffer() as buffer:
                val = bytes(buffer[: _MAX_BYTES + 1])
        super().__set__(obj, val)

    def _validate_value(self, value, allow_None):
        super()._validate_value(value, allow_None)
        if isinstance(value, bytes):
            if len(value) > _MAX_BYTES:
                raise ValueError("PDF bytes exceed 8 MiB. Serve the document at a same-origin URL instead.")
            return
        if value is None:
            return
        if isinstance(value, str):
            url = value.strip()
            if url and urlsplit(url).scheme in ("", "http", "https"):
                return
        raise ValueError("Expected a same-origin HTTP(S) URL or PDF bytes.")


@dataclass(frozen=True)
class Highlight:
    """A named region on a one-based PDF page.

    Use the original, unrotated PDF coordinates (x right, y up), without
    subtracting the crop origin or multiplying by UserUnit. Supply either
    ``bbox=(left, bottom, right, top)`` or one or more flat sequences of four
    (x, y) pairs in perimeter order, e.g. one quad per line. The label is the
    accessible name and defaults to the ID. Use a named color or #RGB/#RRGGBB.
    """

    id: str
    page: int
    bbox: Sequence[float] | None = None
    quads: Sequence[Sequence[float]] | None = None
    color: str = "#ffc107"
    opacity: float = 0.35
    label: str = ""

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("Highlight ID must be a nonempty string.")
        if type(self.page) is not int or self.page < 1:
            raise ValueError("Highlight page must be a positive integer.")
        if not isinstance(self.label, str):
            raise ValueError("Highlight label must be a string.")
        if type(self.opacity) not in (int, float) or not 0 <= self.opacity <= 1:
            raise ValueError("Highlight opacity must be between 0 and 1.")
        if not isinstance(self.color, str) or not (
            self.color.lower() in NamedColor or re.fullmatch(r"#(?:[0-9a-fA-F]{3}){1,2}", self.color)
        ):
            raise ValueError("Expected a named color, #RGB or #RRGGBB.")
        if (self.bbox is None) == (self.quads is None):
            raise ValueError("Supply exactly one of bbox or quads.")
        if self.bbox is not None:
            box = _coordinates(self.bbox, 4)
            if box[0] >= box[2] or box[1] >= box[3]:
                raise ValueError("Expected bbox=(left, bottom, right, top) with positive area.")
            object.__setattr__(self, "bbox", box)
        elif isinstance(self.quads, Sequence) and len(self.quads):
            object.__setattr__(self, "quads", tuple(_quad(q) for q in self.quads))
        else:
            raise ValueError("Expected at least one quad.")

    def _to_model(self):
        quads = self.quads
        if self.bbox is not None:
            x, y, right, top = self.bbox
            quads = [(x, y, right, y, right, top, x, top)]
        return dict(
            id=self.id,
            page=self.page,
            quads=quads,
            color=self.color,
            opacity=self.opacity,
            label=self.label.strip() or self.id,
        )


class _Highlights(param.List):
    def _validate(self, val):
        super()._validate(val)
        if len({h.id for h in val}) != len(val):
            raise ValueError("Highlight IDs must be unique.")


class _OCRTextLayers(param.Dict):
    def __set__(self, obj, val):
        if not isinstance(val, dict) or len(val) > 8:
            raise ValueError("Expected a dictionary of up to 8 OCR pages.")
        layers = {}
        count = length = 0
        for page, layer in val.items():
            if type(page) is not int or not 1 <= page <= 2**31 - 1:
                raise ValueError("Expected a positive OCR page number.")
            if not isinstance(layer, dict) or layer.keys() != {"generation", "words"}:
                raise ValueError("Expected an OCR layer with generation and words.")
            generation = layer["generation"]
            if type(generation) is not int or generation < 0:
                raise ValueError("Expected a nonnegative document generation.")
            words = layer["words"]
            if not isinstance(words, (list, tuple)) or count + len(words) > 4096:
                raise ValueError("Expected a sequence of at most 4096 OCR words in total.")
            count += len(words)
            checked = [_ocr_word(word) for word in words]
            length += sum(len(word["text"]) for word in checked)
            if length > 65536:
                raise ValueError("Expected at most 65536 characters of OCR text in total.")
            layers[page] = dict(generation=generation, words=checked)
        # Validate the entire reply, but never overwrite current words with a late reply.
        if obj is not None and any(
            layer["generation"] != obj.document_generation for layer in layers.values()
        ):
            return
        super().__set__(obj, layers)


class PDFViewer(JSComponent):
    """Read, search and highlight a PDF in a Panel app or notebook.

    When a number occurs several times, name its region instead of searching
    for its text. For example, to show a cell on page 8 of a survey::

        cell = Highlight("south", 8, bbox=(298, 336, 339, 355), label="South basin")
        viewer = PDFViewer(object="/survey.pdf", highlights=[cell])
        viewer.scroll_to_highlight("south")
        viewer.on_event("highlight_click", lambda e: print(e.data["detail"]["id"]))

    Activating a region clears the search and centers the region after the
    page renders. Clicking it sends an event without changing the target.
    Listen with ``viewer.on_event(name, callback)``. ``highlight_click``
    (including Enter or Space) and ``highlight_hover`` report ``id`` and
    ``page`` in ``event.data['detail']``. ``text_select`` reports ``page``,
    ``text`` (up to 4096 UTF-16 code units) and up to 256 ``quads`` in the
    same coordinates as `Highlight`. ``ocr_request`` reports ``page`` and
    ``generation`` when a page without native text or a supplied OCR layer
    comes into view. The viewer drops stale or malformed events before
    callbacks run, but treat browser events as user input, not verified
    document contents.
    """

    active_highlight: str | None = param.String(
        default=None,
        allow_None=True,
        doc="""
        ID to emphasize and bring into view. Set to None to clear the emphasis.""",
    )

    document_generation: int = param.Integer(
        default=0,
        constant=True,
        bounds=(0, None),
        doc="""
        Generation of the current document. Increments when object changes.""",
    )

    frame: bool = param.Boolean(
        default=True,
        doc="""
        Draw the viewer's own border, rounded corners and toolbar background.
        Set to False when embedding it in a card or panel that already frames it.""",
    )

    highlights: list[Highlight] = _Highlights(
        default=[],
        item_type=Highlight,
        doc="""
        Regions with unique IDs. Assign a new list to update the overlay.
        Replacing the document clears the old regions and target.""",
    )

    object: str | bytes | Path | BytesIO | None = _PDFSource(
        default=None,
        doc="""
        Same-origin URL, bytes, Path, BytesIO, or None. Local inputs are copied once, up to 8 MiB.""",
    )

    ocr_text_layers: dict = _OCRTextLayers(
        default={},
        doc="""
        One-based page numbers mapped to {generation, words}. Each word supplies
        text, a quad (top left clockwise in unrotated PDF space) and confidence
        from 0 to 1. Supply words in reading order. Listen for ocr_request for
        the visible page and generation. Replacing the document clears the layers.""",
    )

    page: int = param.Integer(
        default=1,
        bounds=(1, None),
        doc="""
        One-based page number. The viewer clamps this to the last page after loading.""",
    )

    rotation: int = param.Selector(
        default=0,
        objects=[0, 90, 180, 270],
        doc="""
        Clockwise rotation in degrees, in addition to the page's original orientation.""",
    )

    search_query: str = param.String(
        default="",
        doc="""
        Text to find across pages. Set to an empty string to clear the search.""",
    )

    zoom: float = param.Number(
        default=1.0,
        bounds=(0.25, 4),
        doc="""
        Magnification relative to the fitted page width.""",
    )

    _bundle = _DIST / "viewer.js"

    def __init__(self, **params):
        if params.get("sizing_mode") not in ("stretch_both", "stretch_height", "scale_both", "scale_height"):
            params.setdefault("height", 600)
        if "width" not in params:
            params.setdefault("sizing_mode", "stretch_width")
        super().__init__(**params)
        self._restoring_target = False
        self._sync_highlights()
        # A new document can explicitly reuse the same regions or target ID.
        self.param.watch(
            self._sync_highlights, ["object", "highlights", "active_highlight"], onlychanged=False
        )

    @param.depends("object", watch=True)
    def _reset_ocr(self):
        with param.edit_constant(self):
            self.document_generation += 1
        self.ocr_text_layers = {}

    def _process_event(self, event):
        if isinstance(event, DOMEvent) and event.node in _EVENT_FIELDS:
            if not isinstance(event.data, dict):
                return
            detail = _event_detail(event.node, event.data.get("detail"), self.document_generation)
            if detail is None:
                return
            if event.node.startswith("highlight_") and not any(
                h.id == detail["id"] and h.page == detail["page"] for h in self.highlights
            ):
                return
            event.data["detail"] = detail
        super()._process_event(event)

    def _process_property_change(self, msg):
        params = super()._process_property_change(msg)
        # The browser only navigates. Drop writes to state the server owns, and
        # targets that would fail validation, instead of raising on client input.
        for name in ("document_generation", "highlights", "object", "ocr_text_layers"):
            params.pop(name, None)
        target = params.get("active_highlight")
        if target is not None and not any(h.id == target for h in self.highlights):
            del params["active_highlight"]
        return params

    def _sync_highlights(self, *events):
        if self._restoring_target:
            return
        assigned = {event.name: event for event in events}
        replaced = "object" in assigned and assigned["object"].old != self.object
        target = assigned.get("active_highlight")
        regions = assigned.get("highlights")
        active = self.active_highlight
        if replaced and regions is None:
            self.param.update(highlights=[], active_highlight=None)
            if target is not None and active is not None:
                raise ValueError(f"Unknown highlight ID: {active!r}")
            return
        if replaced and target is None:
            self.active_highlight = None
            return
        if active is None:
            return

        page = next((h.page for h in self.highlights if h.id == active), None)
        if events and target is None:
            if page is None:
                self.active_highlight = None
                return
            # Editing other regions must not interrupt a search or turn the page.
            if regions is None or any(h.id == active and h.page == page for h in regions.old):
                return
        if page is None:
            if target is not None:
                # Roll back the ID without navigating to the previous target.
                previous = None if replaced else target.old
                self._restoring_target = True
                try:
                    self.active_highlight = next((h.id for h in self.highlights if h.id == previous), None)
                finally:
                    self._restoring_target = False
            raise ValueError(f"Unknown highlight ID: {active!r}")
        self.param.update(page=page, search_query="")

    def scroll_to_highlight(self, id: str) -> None:
        """Clear the search and center a region, even if it is already active."""
        if id is None:
            raise ValueError("Expected a highlight ID.")
        if id != self.active_highlight:
            self.active_highlight = id
        else:
            self._sync_highlights()
            self._send_msg({"scroll_to_highlight": id})

    def _process_param_change(self, params):
        props = super()._process_param_change(params)
        if "highlights" in props:
            props["highlights"] = [h._to_model() for h in props["highlights"]]
        if "ocr_text_layers" in props:
            props["ocr_text_layers"] = {str(page): layer for page, layer in props["ocr_text_layers"].items()}
        return props

    def _get_model(self, doc, root=None, parent=None, comm=None):
        model = super()._get_model(doc, root, parent, comm)
        # Panel.save supplies a plain Comm, while live notebooks use a subclass.
        constants = {
            "static": not doc.session_context and (comm is None or type(comm) is Comm),
            "dark": config.theme == "dark",
        }
        # Panel resolves both prefixed server and notebook extension URLs. Without
        # an endpoint, the inline module has no sibling URLs to resolve against.
        if model.bundle != "url":
            constants["files"], model.css_bundle = _inline_assets()
        model.data.esm_constants = constants
        return model
