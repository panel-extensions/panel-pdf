# Read a PDF in Panel

Pass PDF bytes to `PDFViewer(object=...)` to send a small file with the app, or give it a URL so the browser requests the file directly. Neither approach needs the browser's built-in PDF plug-in.

## Serve a file from the same site

This example uses Panel 1.10 or later. Put a PDF called `report.pdf` in a directory called `public` next to this script. Panel serves **every file** in that directory. Use it only for public documents.

```python
import panel as pn
from panel_pdf import PDFViewer

viewer = PDFViewer(object="/reports/report.pdf", page=2, height=640)
first = pn.ui.Button(label="Back to start")
first.on_click(lambda event: setattr(viewer, "page", 1))
pn.serve(pn.ui.Column(first, viewer), static_dirs={"reports": "public"})
```

Run the script with Python. Use the arrow buttons to turn the page, or click **Back to start** to change pages from Python. Select text on the page to copy it. An image-only scan has no text to select.

## PDFViewer parameters

- **object**: a relative or absolute HTTP(S) URL on the app's origin, Python `bytes` up to 8 MiB, or `None` to clear the viewer. Python never fetches a URL. The browser rejects cross-origin URLs and redirects, and downloads the entire response before rendering. Choose a trusted endpoint that limits file sizes.
- **page**: an integer starting at 1. It defaults to 1 and follows the viewer's navigation buttons. Replacing the document keeps the page number, clamped to the last page in the new file. Set both together with `viewer.param.update(object=data, page=1)` to start at the beginning.

Each viewer fits one page to the available width. The default height is 600 pixels. Use `sizing_mode="stretch_both"` to let the viewer shrink or grow with its container.

Two viewers can show different pages of the same PDF.

![Side-by-side viewers showing pages 1 and 2 of the survey](images/two-viewers.png)

## Browser requirements and limits

Use a current browser with module workers enabled. The server must allow same-origin scripts, workers and asset requests. The viewer omits annotations, links and form controls. It does not run document actions or embedded scripts. Password-protected and malformed documents show an error. This release targets served Panel apps, not standalone HTML exports.
