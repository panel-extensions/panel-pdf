# pyright: reportAssignmentType=false
from pathlib import Path

import param
from panel.custom import JSComponent

_DIST = Path(__file__).parent / "dist"


class _PDFSource(param.Parameter):
    def _validate_value(self, value, allow_None):
        super()._validate_value(value, allow_None)
        if isinstance(value, bytes):
            if len(value) > 8 * 1024**2:
                raise ValueError("PDF bytes exceed 8 MiB. Serve the document at a same-origin URL instead.")
        elif value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError("Expected a same-origin URL or PDF bytes.")


class PDFViewer(JSComponent):
    """Display one selectable PDF page at a time in a served Panel app."""

    object: str | bytes | None = _PDFSource(
        default=None,
        doc="""
        Same-origin PDF URL, up to 8 MiB of PDF bytes, or None to clear the viewer.""",
    )

    page: int = param.Integer(
        default=1,
        bounds=(1, None),
        doc="""
        One-based page number. The viewer clamps this to the last page after loading.""",
    )

    _bundle = _DIST / "viewer.js"
    _resources = {"pdfjs": [p for p in _DIST.glob("*/**/*") if p.is_file()]}

    def __init__(self, **params):
        params.setdefault("height", 600)
        if "width" not in params:
            params.setdefault("sizing_mode", "stretch_width")
        super().__init__(**params)
