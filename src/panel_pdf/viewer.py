# pyright: reportAssignmentType=false
from functools import cache
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import param
from bokeh.embed.bundle import extension_dirs
from panel import config
from panel.custom import JSComponent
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
    return files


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


class PDFViewer(JSComponent):
    """Read and search a PDF in a Panel app or notebook."""

    object: str | bytes | Path | BytesIO | None = _PDFSource(
        default=None,
        doc="""
        Same-origin URL, bytes, Path, BytesIO, or None. Local inputs are copied once, up to 8 MiB.""",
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
            model.css_bundle = (_DIST / "viewer.css").read_text(encoding="utf-8")
            constants["files"] = _inline_assets()
        model.data.esm_constants = constants
        return model
