import json
from importlib.metadata import distribution
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont
from reportlab.pdfbase.pdfmetrics import stringWidth

import panel_pdf
from panel_pdf import PDFViewer

DIST = Path(panel_pdf.__file__).parent / "dist"
VERSION = json.loads(Path("package-lock.json").read_text())["packages"]["node_modules/pdfjs-dist"]["version"]


def test_wheel_assets():
    """The wheel, not a local node_modules, supplies the matching worker and notices."""
    files = {str(f) for f in distribution("panel-pdf").files}
    assert "panel_pdf/dist/viewer.js" in files
    assert "panel_pdf/dist/viewer.css" in files
    assets = DIST / VERSION
    worker = (assets / "pdf.worker.js").read_text(encoding="utf-8")
    for js in [(DIST / "viewer.js").read_text(encoding="utf-8"), worker]:
        assert f"pdfjsVersion = {VERSION}" in js
        assert "Mozilla Foundation" in js
        assert "new Function(" not in js and "eval(" not in js
    for style in ["Regular", "Italic", "Bold", "BoldItalic"]:
        assert f"LiberationSans-{style}.ttf" not in worker
        assert f"Arimo-{style}.ttf" in worker
    assert "Apache License" in (assets / "LICENSE_PDFJS").read_text()
    assert len(list(assets.glob("cmaps/*.bcmap"))) == 168
    assert "Adobe" in (assets / "cmaps/LICENSE").read_text()
    assert "CC0" in (assets / "iccs/LICENSE").read_text()
    assert (assets / "iccs/CGATS001Compat-v2-micro.icc").is_file()
    assert len(list(assets.glob("standard_fonts/Foxit*.pfb"))) == 10
    assert "PDFium" in (assets / "standard_fonts/LICENSE_FOXIT").read_text()
    assert "SIL Open Font License" in (assets / "standard_fonts/LICENSE_ARIMO").read_text()
    assert not any(
        "Liberation" in f or "quickjs" in f or "sandbox" in f or "node_modules" in f for f in files
    )
    for decoder in ("jbig2", "openjpeg", "qcms"):
        for prefix in ("LICENSE_", "LICENSE_PDFJS_"):
            assert (assets / "wasm" / (prefix + decoder.upper())).stat().st_size
    assert {p.stem for p in assets.glob("wasm/*.wasm")} == {"jbig2", "openjpeg", "qcms_bg"}


@pytest.mark.parametrize("style", ["Regular", "Bold", "Italic", "BoldItalic"])
def test_helvetica_metrics(style):
    """Verify printable ASCII advance widths in thousandths of an em."""
    face = "Helvetica" if style == "Regular" else f"Helvetica-{style.replace('Italic', 'Oblique')}"
    with TTFont(DIST / VERSION / f"standard_fonts/Arimo-{style}.ttf") as font:
        for code in range(32, 127):
            width = font["hmtx"][font.getBestCmap()[code]][0] * 1000 / font["head"].unitsPerEm
            assert round(width) == pytest.approx(stringWidth(chr(code), face, 1000), abs=1)


def test_source_and_page_validation():
    viewer = PDFViewer(object=b"a" * 8_388_608)
    assert viewer.page == 1
    for invalid in [b"a" * 8_388_609, 1, "", Path("sample.pdf")]:
        with pytest.raises(ValueError):
            viewer.object = invalid
    with pytest.raises(ValueError):
        viewer.page = 0
