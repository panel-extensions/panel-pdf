"""Build the browser bundle and copy only reviewed PDF.js resources."""

import json
import shutil
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

PACKAGE = Path("src/panel_pdf")
DIST = PACKAGE / "dist"
PDFJS = Path("node_modules/pdfjs-dist")
ARIMO = Path("node_modules/@expo-google-fonts/arimo")
FONTS = {
    "Regular": "400Regular",
    "Italic": "400Regular_Italic",
    "Bold": "700Bold",
    "BoldItalic": "700Bold_Italic",
}


def bundle():
    core = (PDFJS / "build/pdf.mjs").read_text("utf-8")
    notice = core[: core.index(";//")]
    subprocess.run(
        [
            "esbuild",
            PACKAGE / "models/pdf_viewer.js",
            "--bundle",
            "--format=esm",
            "--minify",
            "--target=esnext",
            "--platform=browser",
            f"--banner:js={notice}// Bundled for panel-pdf",
            f"--outfile={DIST}/viewer.js",
        ],
        check=True,
    )
    # Only the native text layer is mounted. Other layers reference unshipped icons.
    css = (PDFJS / "web/pdf_viewer.css").read_text("utf-8")
    text_layer = css[css.index(".textLayer {") : css.index(".textLayerImages {")]
    rotation = css[css.index('\n[data-main-rotation="90"] {') : css.index("\n.pdfViewer {")]
    (DIST / "viewer.css").write_text(
        css[: css.index(":root")]
        + "/* Text layer excerpt for panel-pdf */\n"
        + text_layer
        + rotation
        + (PACKAGE / "models/pdf_viewer.css").read_text("utf-8"),
        "utf-8",
    )


def copy_assets():
    version = json.loads((PDFJS / "package.json").read_text("utf-8"))["version"]
    if version != "6.5.438":
        raise ValueError("Review the PDF.js assets and licenses before updating the approved version.")
    assets = DIST / version
    assets.mkdir()
    shutil.copy(PDFJS / "LICENSE", assets / "LICENSE_PDFJS")
    for folder, patterns in {
        "cmaps": ["*.bcmap", "LICENSE"],
        "iccs": ["CGATS001Compat-v2-micro.icc", "LICENSE"],
        "standard_fonts": ["Foxit*.pfb", "LICENSE_FOXIT"],
        "wasm": [
            "jbig2.wasm",
            "openjpeg.wasm",
            "qcms_bg.wasm",
            "jbig2_nowasm_fallback.js",
            "openjpeg_nowasm_fallback.js",
            "LICENSE_JBIG2",
            "LICENSE_OPENJPEG",
            "LICENSE_QCMS",
            "LICENSE_PDFJS_JBIG2",
            "LICENSE_PDFJS_OPENJPEG",
            "LICENSE_PDFJS_QCMS",
        ],
    }.items():
        target = assets / folder
        target.mkdir()
        for pattern in patterns:
            files = list((PDFJS / folder).glob(pattern))
            if not files:
                raise FileNotFoundError(f"Missing PDF.js asset: {folder}/{pattern}")
            for file in files:
                shutil.copy(file, target)

    worker = (PDFJS / "build/pdf.worker.mjs").read_text("utf-8")
    fonts = assets / "standard_fonts"
    shutil.copy(ARIMO / "LICENSE_FONT", fonts / "LICENSE_ARIMO")
    for style, name in FONTS.items():
        filename = f"Arimo-{style}.ttf"
        shutil.copy(ARIMO / name / f"Arimo_{name}.ttf", fonts / filename)
        worker = worker.replace(f"LiberationSans-{style}.ttf", filename)
    (assets / "pdf.worker.js").write_text(
        "// Modified by panel-pdf to use Arimo for sans-serif fallback.\n" + worker, "utf-8"
    )


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        subprocess.run(
            [shutil.which("npm") or "npm", "ci", "--ignore-scripts", "--omit=optional", "--no-audit"],
            check=True,
        )
        if DIST.exists():
            shutil.rmtree(DIST)
        DIST.mkdir()
        copy_assets()
        bundle()
