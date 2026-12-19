# panel-pdf

Read and search a PDF in a [Panel](https://panel.holoviz.org/) app or [Jupyter notebook](docs/index.md#use-a-live-notebook-offline). You can read and set the page, zoom, rotation and search text from Python. The wheel includes PDF.js and its worker, so the viewer needs no CDN.

![Offline viewer showing the first page of a survey](docs/images/offline.png)

## Try it

With Panel 1.10 or later, install the wheel with `pip install path/to/panel_pdf-*.whl`, save this as `app.py` and run `panel serve app.py --show`:

```python
import panel as pn
from panel_pdf import PDFViewer

pn.extension()
upload = pn.ui.FileInput(accept=".pdf")
viewer = PDFViewer(object=upload.param.value, height=660)
pn.ui.Column(upload, viewer).servable()
```

Choose a PDF up to 8 MiB. For larger documents, [serve the file at a same-origin URL](docs/index.md).

## Build and test

With [Pixi](https://pixi.sh) installed, run these commands from a checkout:

```sh
pixi run -e build build-wheel
pixi run -e build check-wheel
pixi run pip install --no-deps --force-reinstall dist/*.whl
pixi run playwright install chromium
pixi run test
pixi run lint
pixi run docs-build
```

The tests exercise the installed wheel. To include the live offline notebook tests, run `pixi run pip install jupyterlab ipykernel` before `pixi run test`.

For local development, `pixi run postinstall` rebuilds the assets and installs the package in editable mode. Source builds require Node.js with npm and esbuild. The Hatch hook uses `npm ci`, so builds need registry access or a populated npm cache. Running the wheel needs only Python dependencies and a modern browser.

The extension uses the BSD 3-Clause license. See [Third-party assets](docs/assets.md) for redistribution and update instructions.
