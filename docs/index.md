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

![Page 25 of the survey in dark mode with thumbnails and the search match Lagoon](images/dark-search.png)

While the viewer has focus:

| Keys | Action |
| --- | --- |
| Ctrl+F or Cmd+F | Focus **Find in PDF** |
| Enter or Shift+Enter in the search box | Next or previous match |
| Left and Right, or Page Up and Page Down | Previous or next page |
| + or - | Zoom in or out |
| 0 | Fit the page width |
| R | Rotate clockwise |

Select text to copy it. An image-only scan has no text to search or select.

## PDFViewer parameters

- **object**: a relative or absolute HTTP(S) URL on the app's origin, `bytes`, `pathlib.Path`, `io.BytesIO`, or `None` to clear the viewer. Pass a `Path` only for a trusted local file. The viewer snapshots local inputs as bytes on assignment, up to 8 MiB, without moving the stream position. A string is always a URL.
- **page**: an integer starting at 1. Replacing the document keeps the page number, clamped to the last page. Use `viewer.param.update(object=data, page=1)` to start at the beginning.
- **zoom**: a factor from 0.25 to 4, relative to the fitted width. The default is 1. The viewer limits the rendered page to 8192 CSS pixels per side.
- **rotation**: `0` (default), `90`, `180` or `270` degrees clockwise from the page's original orientation.
- **search_query**: text to find throughout the PDF. Set it to `""` to clear highlights.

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
