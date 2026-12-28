# Read a PDF in Panel

`PDFViewer` shows one selectable page at a time. Use a URL for a long document or pass a small local file to send it with the app. Neither approach needs the browser's PDF plug-in.

## Serve a file from the same site

This example uses Panel 1.10 or later. Put `report.pdf` in a directory called `public` next to this script. Panel serves **every file** in that directory. Use it only for public documents.

```python
import panel as pn
from panel_pdf import PDFViewer

viewer = PDFViewer(object="/reports/report.pdf", page=2, height=640)
first = pn.ui.Button(label="Back to start")
first.on_click(lambda event: setattr(viewer, "page", 1))
pn.serve(pn.ui.Column(first, viewer), static_dirs={"reports": "public"})
```

Run the script with Python. Use the arrow buttons to turn the page, or click **Back to start** to change pages from Python. The viewer follows links to other pages in the PDF, but not links to other documents or sites. It omits forms and does not run document scripts. Password-protected and malformed documents show an error.

### Large files and access control

The browser requests the first 64 KiB, then asks for the ranges PDF.js needs. Serve uncompressed bytes with `206 Partial Content` and an accurate `Content-Range`. A server that ignores the first range and returns `200 OK` sends the entire file. In the 48-page test survey, first paint transferred 180 kB out of 3.52 MB. The amount depends on how the PDF stores its pages, fonts and images. Searching all pages can read the entire document.

Use a stable URL per document version. Python never fetches a URL. The browser sends same-origin credentials and rejects cross-origin URLs and redirects. For private documents, check access on **each** request. If a range request fails or the server changes the document's strong ETag, the viewer clears the page and thumbnails. Switching tabs or scrolling back to the viewer won't retry the request. Access changes cannot recall bytes already delivered. Clear `viewer.object` when the app learns that access has ended.

## Find text and turn pages

Open **Thumbnails** to browse the pages. The viewer draws only the thumbnails in view and stops drawing when hidden. The controls follow the Panel or notebook theme, falling back to the browser's color preference. Paper stays white.

Inside a `panel.ui` app the toolbar takes its colors, font and corner radius from the app's Material theme and follows its light and dark toggle. On its own, the viewer uses its built-in palette.

![Page 25 of the survey in dark mode with thumbnails and the search match Lagoon](images/dark-search.png)

While the viewer has focus:

| Keys | Action |
| --- | --- |
| Ctrl+F or Cmd+F | Open and focus **Find in PDF** |
| Enter or Shift+Enter in the search box | Next or previous match |
| Escape | Close **Find in PDF** and clear matches |
| Left and Right, or Page Up and Page Down | Previous or next page |
| + or - | Zoom in or out |
| 0 | Fit the page width |
| R | Rotate clockwise |

Select text to copy it. **Find in PDF** searches the PDF's own text. For an image-only scan you can supply recognized words for selection and copying.

## Embed in a card or panel

The viewer draws its own border, rounded corners and toolbar background. When it sits inside a card or panel that already frames it, pass `frame=False` so the toolbar sits directly on the host surface:

```python
import panel as pn
from panel_pdf import PDFViewer

viewer = PDFViewer(object="/reports/report.pdf", frame=False, height=520)
card = pn.ui.Card(viewer, title="Source", sizing_mode="stretch_width")
pn.serve(card, static_dirs={"reports": "public"})
```

As in the first example, Panel serves every file in `public`, so keep only public documents there.

![A viewer without its own frame inside a dark Material card](images/embedded-dark.png)

## Highlight a region and read selections

A search for `28.4` finds both readings in the table below. To point to the second one, give `Highlight` a unique ID, a one-based page number and a box `(left, bottom, right, top)`. In the server example above, add this before `pn.serve`:

```python
from panel_pdf import Highlight

cell = Highlight("south", 8, bbox=(298, 336, 339, 355), label="South basin temperature")
viewer.highlights = [cell]
viewer.scroll_to_highlight("south")
viewer.on_event("highlight_click", lambda event: print(event.data["detail"]["id"]))
```

![The second 28.4 on page 8 is highlighted](images/second-reading.png)

For a passage spanning several lines, pass `quads` instead of `bbox`. Each quad contains eight numbers: the x and y coordinates of four corners in order around the perimeter. Use the original unrotated PDF coordinates, with x increasing to the right and y increasing upwards. Keep the crop origin and leave `UserUnit` scaling to the viewer. You can set `color` and `opacity` on each region. The accessible name defaults to its ID.

Click a highlight or focus it and press Enter or Space to send `highlight_click`. Moving the pointer over it sends `highlight_hover`. Both report `id` and `page` without changing the active highlight. You can still drag across the text to select and copy it.

![Text selected across two highlighted lines on a rotated page](images/rotated-selection.png)

A `text_select` callback receives the page, selected text and quads in the same PDF coordinates. For example, to mark the latest selection:

```python
def mark_selection(event):
    detail = event.data["detail"]
    print(detail["text"])
    viewer.highlights = [cell, Highlight("selection", detail["page"], quads=detail["quads"])]

viewer.on_event("text_select", mark_selection)
```

The viewer sends at most 4096 UTF-16 code units of text and 256 quads. Treat browser events as user input, not verified document contents.

## Select text on a scan

`PDFViewer` doesn't run OCR. If you have word boxes, give them to `ocr_text_layers` in reading order. The viewer puts transparent text over the image, so you can select and copy it or use the same `text_select` callback as for a native page. It ignores OCR on pages that already have text.

![South basin selected on a rotated scan beside its highlighted reading](images/rotated-ocr.png)

This example uses Pillow to make a one-page scan. At 72 dpi each pixel corresponds to one PDF unit, but PDF y coordinates increase upwards. For example, the top of the word at pixel 48 has PDF y coordinate `160 - 48 = 112`.

```python
from io import BytesIO

import panel as pn
from PIL import Image, ImageDraw, ImageFont
from panel_pdf import PDFViewer

image = Image.new("RGB", (320, 160), "white")
font = ImageFont.load_default(size=24)  # Pillow 10.1 or later
draw = ImageDraw.Draw(image)
draw.text((32, 48), "South", font=font, fill="black", anchor="lt")
draw.text((106, 48), "basin", font=font, fill="black", anchor="lt")
scan = BytesIO()
image.save(scan, format="PDF", resolution=72)

words = [
    dict(text="South", quad=(32, 112, 98, 112, 98, 88, 32, 88), confidence=0.97),
    dict(text="basin", quad=(106, 112, 164, 112, 164, 88, 106, 88), confidence=0.89),
]
viewer = PDFViewer(object=scan, ocr_text_layers={1: {"generation": 0, "words": words}})
viewer.on_event("text_select", lambda event: print(event.data["detail"]))
pn.serve(viewer)
```

Start each quad at the word's top left and go clockwise in the original, unrotated PDF coordinates. Confidence ranges from 0 to 1 and doesn't affect which words appear. The viewer joins words with spaces and treats markup as plain text. Omit control characters such as tabs and line breaks from each word.

On a live server or kernel, you can supply just the visible page. Instead of passing `ocr_text_layers` up front, register this callback before showing the viewer:

```python
viewer = PDFViewer(object=scan)

def on_request(event):
    request = event.data["detail"]
    if request["page"] == 1 and request["generation"] == viewer.document_generation:
        viewer.ocr_text_layers = {1: {"generation": request["generation"], "words": words}}

viewer.on_event("ocr_request", on_request)
```

`ocr_request` fires when a page without native text or a supplied OCR layer comes into view. Supply `words=[]` for a blank page to prevent further requests for it. Thumbnails don't request words. If you fetch words asynchronously, check access, page and generation again before sending them. Return the **requested** generation, not the current one. Replacing `object` clears the layers, and the viewer ignores replies for other generations. Only the visible page has a text layer in the browser, but all the words you supply are sent to it, including in saved HTML.

## PDFViewer parameters

- **object**: a relative or absolute HTTP(S) URL on the app's origin, `bytes`, `pathlib.Path`, `io.BytesIO`, or `None` to clear the viewer. Pass a `Path` only for a trusted local file. The viewer snapshots local inputs as bytes on assignment, up to 8 MiB, without moving the stream position. A string is always a URL.
- **document_generation**: a read-only counter starting at 0. Changing `object` increments it.
- **ocr_text_layers**: a dictionary keyed by one-based page number. Supply up to 8 pages, 4096 words and 65,536 characters in total, with at most 256 characters per word. Assign a new dictionary to update the words or `{}` to remove them. When replacing a document, set `viewer.object` first, then read `viewer.document_generation` and assign the new layers separately, or supply them in an `ocr_request` callback. Setting both in one `param.update` call clears the layers.
- **page**: an integer starting at 1. Replacing the document keeps the page number, clamped to the last page. Use `viewer.param.update(object=data, page=1)` to start at the beginning.
- **zoom**: a factor from 0.25 to 4, relative to the fitted width. The default is 1. The viewer limits the rendered page to 8192 CSS pixels per side.
- **rotation**: `0` (default), `90`, `180` or `270` degrees clockwise from the page's original orientation.
- **frame**: `True` (default) draws the viewer's own border, rounded corners and toolbar background. Set it to `False` inside a card or panel that already frames the viewer.
- **search_query**: text to find throughout the PDF. Set it to `""` to clear search matches.
- **highlights**: a list of `Highlight` regions. Assign a new list to update the overlay.
- **active_highlight**: the ID of a region to emphasize and center, or `None` to clear the emphasis. Activating a region clears the search. Use `viewer.scroll_to_highlight(id)` to return to a region even if it is already active.

Replacing `object` clears the old regions and target. To open another document at a marked region, supply both in the same call: `viewer.param.update(object=data, highlights=[cell], active_highlight="south")`.

On a live server or kernel, navigation and search update these parameters in Python. Setting them in Python updates the controls. Each viewer keeps its own state and defaults to a height of 600 pixels. Use `sizing_mode="stretch_both"` to let the viewer resize with its container.

![Two independent viewers showing different pages of the same survey](images/two-viewers.png)

## Use a live notebook offline

Install Panel and `panel-pdf` in both the Jupyter server and kernel environments. Restart JupyterLab after installation. With Panel 1.11 or later and its Jupyter server extension enabled, run this cell next to a small `report.pdf`:

```python
from pathlib import Path

import panel as pn
from panel_pdf import PDFViewer

pn.extension(notebook_resources="jupyter")
viewer = PDFViewer(object=Path("report.pdf"))
viewer
```

Turn a page and evaluate `viewer.page` in a new cell. The example below uses a Python watcher to search for each site's number when the page changes.

![JupyterLab showing a search for site 02 after turning the page](images/notebook.png)

If the server extension is unavailable, use `pn.extension(inline=True)` instead, before displaying any components. This embeds the viewer, worker and supporting files in the output. It adds several MiB per viewer. Restart the kernel before switching resource modes.

## Save a browser-only copy

```python
from pathlib import Path
from panel_pdf import PDFViewer

PDFViewer(object=Path("report.pdf")).save("report.html", resources="inline")
```

Open the HTML file locally. **Browser only** means the controls work without a kernel, but Python callbacks and parameter updates do not run. The file contains the entire document. A URL input still needs its same-origin server, so use a local input for a portable copy.

Use a current browser. For served assets, allow scripts, workers and asset requests from the same origin. Inline output also needs `blob:` in `worker-src` and permission for Panel's inline scripts, styles and module loader. WebAssembly decoders may require `wasm-unsafe-eval` in `script-src`. If your Content Security Policy prohibits inline resources, use a served app or the notebook extension instead. See [Third-party assets](assets.md) for the packaged resources.
