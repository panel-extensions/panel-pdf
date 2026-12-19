import json
import os
import subprocess
import sys
from io import BytesIO
from urllib.parse import urlsplit

import panel as pn
import pytest
from panel.tests.util import serve_component, wait_until
from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas
from tornado.web import RequestHandler

from panel_pdf import PDFViewer


@pytest.fixture(autouse=True)
def offline(page):
    external = []
    errors = []

    def local_only(route):
        url = urlsplit(route.request.url)
        if url.scheme in ("http", "https") and url.hostname != "127.0.0.1":
            external.append(url.hostname)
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


def survey(count=3, padding=0):
    data = BytesIO()
    canvas = Canvas(data, pagesize=(480, 520), invariant=True, pageCompression=0)
    for number in range(1, count + 1):
        canvas.bookmarkPage(str(number))
        canvas.setFillColorRGB(0.06, 0.21, 0.36)
        canvas.setFont("Helvetica-Bold", 12)
        canvas.drawString(40, 470, f"ESTUARY SURVEY     /     SITE {number:02}")
        canvas.setFont("Helvetica-Bold", 26)
        canvas.drawString(40, 416, "Waterbird counts")
        canvas.setFont("Helvetica", 14)
        canvas.drawString(40, 383, "Birds recorded by habitat during the spring census")
        for i, habitat in enumerate(["Marsh", "Lagoon", "Inlet", "Sandbar"]):
            y = 320 - i * 50
            canvas.drawString(40, y, habitat)
            value = (number * 31 + i * 72) % 204 + 65
            canvas.setFillColorRGB(0.05, 0.48, 0.5)
            canvas.rect(122, y - 4, value, 18, fill=1, stroke=0)
            canvas.setFillColorRGB(0.06, 0.21, 0.36)
            canvas.drawString(132 + value, y, str(value))
        canvas.drawString(40, 56, "Go to middle site")
        canvas.linkRect("Middle", str(count // 2 + 1), [38, 50, 165, 74], relative=0)
        canvas.addLiteral("%" + "x" * padding)
        canvas.showPage()
    canvas.save()
    return data.getvalue()


@pytest.fixture(scope="module")
def long_pdf():
    return survey(48, 72_000)


def serve_ranges(page, data, *, status=206):
    transfers = []

    class Report(RequestHandler):
        def get(self):
            start, end = map(int, self.request.headers["Range"].removeprefix("bytes=").split("-"))
            chunk = data[start : end + 1]
            self.set_status(status)
            if status == 206:
                self.set_header("Content-Range", f"bytes {start}-{start + len(chunk) - 1}/{len(data)}")
            elif status == 200:
                chunk = data
            else:
                chunk = b""
            self.set_header("Content-Type", "application/pdf")
            self.finish(chunk)
            transfers.append((start, len(chunk)))

    viewer = PDFViewer(object="/lab/report.pdf", width=820, height=680)
    serve_component(page, viewer, prefix="/lab", suffix="/lab/", extra_patterns=[(r"/report\.pdf", Report)])

    def revoke(code):
        nonlocal status
        status = code

    return transfers, revoke


def test_partial_load_and_internal_destination(page, long_pdf):
    """Navigation must fetch new bytes without downloading every page on first paint."""
    transfers, _ = serve_ranges(page, long_pdf)
    layer = page.locator(".textLayer")
    expect(layer).to_contain_text("SITE 01")
    assert "/lab/static/extensions/panel-pdf/" in page.workers[0].url
    first = sum(size for _, size in transfers)
    assert 0 < first < len(long_pdf) // 4
    page.get_by_role("button", name="Go to document destination").click()
    expect(layer).to_contain_text("SITE 25")
    assert first < sum(size for _, size in transfers) < len(long_pdf) // 2
    assert max(size for _, size in transfers) <= 65536


@pytest.mark.parametrize("code", [403, 416])
def test_access_lost_during_navigation(page, long_pdf, code):
    _, revoke = serve_ranges(page, long_pdf)
    expect(page.locator(".textLayer")).to_contain_text("SITE 01")
    revoke(code)
    page.get_by_role("button", name="Go to document destination").click()
    expect(page.get_by_text("Could not open PDF")).to_be_visible()
    expect(page.locator(".pdf-reader canvas, .textLayer")).to_have_count(0)
    wait_until(lambda: not page.workers, page)


def test_full_response_fallback(page):
    data = survey()
    transfers, _ = serve_ranges(page, data, status=200)
    expect(page.locator(".textLayer")).to_contain_text("SITE 01")
    page.get_by_role("button", name="Next page").click()
    expect(page.locator(".textLayer")).to_contain_text("SITE 02")
    assert transfers == [(0, len(data))]


def test_dark_search_and_lazy_thumbnails(page, long_pdf, output_path):
    page.emulate_media(color_scheme="dark")
    serve_ranges(page, long_pdf)
    reader = page.locator(".pdf-reader")
    expect(reader.locator(".textLayer")).to_contain_text("SITE 01")
    expect(reader.locator("nav")).to_have_css("background-color", "rgb(32, 42, 57)")
    expect(reader.locator("nav")).to_have_css("color", "rgb(237, 244, 255)")
    expect(reader.locator(".pdf-page")).to_have_css("background-color", "rgb(255, 255, 255)")
    expect(reader.locator("aside canvas")).to_have_count(0)
    reader.get_by_role("button", name="Thumbnails").click()
    first = reader.get_by_role("button", name="Show page 1", exact=True)
    expect(first.locator("canvas")).to_be_visible()
    assert reader.locator("aside canvas").count() <= 5
    middle = reader.get_by_role("button", name="Show page 25")
    middle.scroll_into_view_if_needed()
    expect(middle.locator("canvas")).to_be_visible()
    expect(first.locator("canvas")).to_have_count(0)
    middle.click()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 25")
    query = reader.get_by_role("searchbox")
    query.fill("Lagoon")
    expect(reader.locator(".pdf-find output")).to_have_text("25/48", timeout=15000)
    expect(reader.locator(".highlight.selected")).to_have_text("Lagoon")
    reader.get_by_role("button", name="Next match").click()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 26")
    reader.get_by_role("button", name="Previous match").click()
    expect(reader.locator(".textLayer")).to_contain_text("SITE 25")
    expect(reader.locator(".highlight.selected")).to_be_visible()
    reader.screenshot(path=f"{output_path}/dark-search.png")
    query.fill("")
    expect(reader.locator(".highlight")).to_have_count(0)


def test_scoped_shortcuts_and_two_way_sync(page):
    left, right = (PDFViewer(object=survey(), width=480) for _ in range(2))
    change = pn.ui.Button(label="Set from Python")
    change.on_click(lambda _: left.param.update(rotation=180, zoom=0.75, search_query="SITE 03"))
    serve_component(page, pn.ui.Column(change, pn.ui.Row(left, right)))
    first = page.locator(".pdf-reader").first
    expect(page.locator(".textLayer")).to_have_count(2)
    first.press("ArrowRight")
    first.press("+")
    first.press("r")
    wait_until(lambda: (left.page, left.zoom, left.rotation) == (2, 1.25, 90), page)
    first.press("Control+f")
    query = first.get_by_role("searchbox")
    expect(query).to_be_focused()
    query.fill("Lagoon")
    query.press("ArrowLeft")
    wait_until(lambda: left.search_query == "Lagoon", page)
    expect(first.locator(".highlight.selected")).to_be_visible()
    assert left.page == 2
    query.press("Enter")
    wait_until(lambda: left.page == 3, page)
    query.press("Shift+Enter")
    wait_until(lambda: left.page == 2, page)
    assert (right.page, right.zoom, right.rotation, right.search_query) == (1, 1, 0, "")
    page.get_by_text("Set from Python").click()
    expect(query).to_have_value("SITE 03")
    expect(first.get_by_role("button", name="Fit width")).to_have_text("75%")
    expect(first.locator(".textLayer")).to_have_attribute("data-main-rotation", "180")
    expect(first.locator(".textLayer")).to_contain_text("SITE 03")
    wait_until(lambda: left.page == 3, page)


def test_hidden_viewer_stops_drawing(page):
    viewer = PDFViewer(object=survey(), width=760)
    toggle = pn.ui.Button(label="Toggle viewer")
    toggle.on_click(lambda _: setattr(viewer, "visible", not viewer.visible))
    serve_component(page, pn.ui.Column(toggle, viewer))
    expect(page.locator(".textLayer")).to_be_visible()
    page.get_by_role("button", name="Thumbnails").click()
    expect(page.locator("aside canvas").first).to_be_visible()
    page.get_by_text("Toggle viewer").click()
    expect(page.locator(".pdf-reader canvas")).to_have_count(0)
    page.get_by_text("Toggle viewer").click()
    expect(page.locator(".textLayer")).to_be_visible()
    expect(page.locator("aside canvas").first).to_be_visible()


def test_static_inline_export(page, tmp_path):
    """All viewer resources and interactions survive without any Python process."""
    # Panel remembers optional UI extensions imported earlier in this process.
    # Export in a fresh session so the file contains only this component.
    (tmp_path / "survey.pdf").write_bytes(survey())
    path = tmp_path / "reader.html"
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
from panel_pdf import PDFViewer
viewer = PDFViewer(object=Path('survey.pdf'), width=720)
viewer.save('reader.html', resources='inline')
""",
        ],
        cwd=tmp_path,
        check=True,
    )
    page.goto(path.as_uri())
    expect(page.get_by_text("Browser only")).to_be_visible()
    expect(page.locator(".textLayer")).to_contain_text("SITE 01")
    page.get_by_role("button", name="Next page").click()
    expect(page.locator(".textLayer")).to_contain_text("SITE 02")
    assert page.workers[0].url.startswith("blob:")


@pytest.mark.timeout(90)
@pytest.mark.parametrize("inline", [False, True])
def test_live_notebook(page, tmp_path, output_path, inline):
    """Use a real IPython kernel, local extension URLs and a round trip through a Python watcher."""
    pytest.importorskip("jupyterlab")
    import nbformat

    (tmp_path / "survey.pdf").write_bytes(survey())
    notebook = nbformat.v4.new_notebook(
        metadata={"kernelspec": {"name": "python3", "language": "python", "display_name": "Python 3"}},
        cells=[
            nbformat.v4.new_code_cell(f"""from pathlib import Path
import panel as pn
from panel_pdf import PDFViewer

pn.extension(inline={inline}, notebook_resources='jupyter')
viewer = PDFViewer(object=Path('survey.pdf'), width=760, height=530)
viewer.param.watch(lambda e: setattr(viewer, 'search_query', f'SITE {{e.new:02}}'), 'page')
viewer""")
        ],
    )
    nbformat.write(notebook, tmp_path / "survey.ipynb")
    runtime = tmp_path / ".runtime"
    env = dict(os.environ, JUPYTER_RUNTIME_DIR=str(runtime), JUPYTER_CONFIG_DIR=str(tmp_path / ".config"))
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "jupyterlab",
            "--no-browser",
            "--ServerApp.ip=127.0.0.1",
            "--LabApp.extension_manager=readonly",
        ],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        info = runtime / f"jpserver-{server.pid}.json"
        wait_until(lambda: info.exists() or server.poll() is not None, page, timeout=30000)
        details = json.loads(info.read_text())
        page.set_viewport_size({"width": 1320, "height": 1060})
        page.goto(details["url"] + "lab/tree/survey.ipynb")
        login = page.locator("input[name=password]").first
        login.fill(details["token"])
        login.press("Enter")
        page.locator(".jp-Notebook .jp-CodeCell .cm-content").first.click(timeout=15000)
        page.keyboard.press("Control+Enter")
        reader = page.locator(".pdf-reader")
        expect(reader.locator(".textLayer")).to_contain_text("SITE 01", timeout=20000)
        expect(reader.get_by_text("Browser only")).to_be_hidden()
        if inline:
            assert any(w.url.startswith("blob:") for w in page.workers)
        else:
            assert any("/panel-preview/static/extensions/panel-pdf/" in w.url for w in page.workers)
        reader.get_by_role("button", name="Next page").click()
        expect(reader.get_by_role("searchbox")).to_have_value("SITE 02")
        expect(reader.locator(".highlight.selected").first).to_be_visible()
        if not inline:
            page.locator(".jp-Notebook .jp-CodeCell").first.scroll_into_view_if_needed()
            page.screenshot(
                path=f"{output_path}/notebook.png", clip={"x": 0, "y": 0, "width": 1320, "height": 900}
            )
    finally:
        server.terminate()
        server.wait(timeout=15)


def test_local_inputs_are_capped_snapshots(tmp_path):
    path = tmp_path / "test.pdf"
    path.write_bytes(b"first")
    viewer = PDFViewer(object=path)
    path.unlink()
    assert viewer.object == b"first"
    stream = BytesIO(b"second")
    stream.seek(3)
    viewer.object = stream
    assert stream.tell() == 3
    stream.close()
    assert viewer.object == b"second"
    path.write_bytes(b"x" * (8 * 1024**2 + 1))
    for value in (path, BytesIO(path.read_bytes())):
        with pytest.raises(ValueError, match="8 MiB"):
            viewer.object = value
    with pytest.raises(ValueError):
        viewer.zoom = 0
    with pytest.raises(ValueError):
        viewer.rotation = 45
