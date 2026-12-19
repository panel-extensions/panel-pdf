"""Build the browser bundle and copy only reviewed PDF.js resources."""

import json
import shutil
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

FONTS = {
    "Regular": "400Regular",
    "Italic": "400Regular_Italic",
    "Bold": "700Bold",
    "BoldItalic": "700Bold_Italic",
}


def bundle(root, pdfjs, dist):
    models = dist.parent / "models"
    core = (pdfjs / "build/pdf.mjs").read_text("utf-8")
    notice = core[: core.index(";//")]
    subprocess.run(
        [
            shutil.which("esbuild") or "esbuild",
            models / "pdf_viewer.js",
            "--bundle",
            "--format=esm",
            "--minify",
            "--target=esnext",
            "--platform=browser",
            f"--banner:js={notice}// Bundled for panel-pdf",
            f"--outfile={dist}/viewer.js",
        ],
        cwd=root,
        check=True,
    )
    # Only the native text layer is mounted. Other layers reference unshipped icons.
    css = (pdfjs / "web/pdf_viewer.css").read_text("utf-8")
    text_layer = css[css.index(".textLayer {") : css.index(".textLayerImages {")]
    rotation = css[css.index('\n[data-main-rotation="90"] {') : css.index("\n.pdfViewer {")]
    (dist / "viewer.css").write_text(
        css[: css.index(":root")]
        + "/* Text layer excerpt for panel-pdf */\n"
        + text_layer
        + rotation
        + (models / "pdf_viewer.css").read_text("utf-8"),
        "utf-8",
    )


def copy_assets(root, pdfjs, dist):
    arimo = root / "node_modules/@expo-google-fonts/arimo"
    version = json.loads((pdfjs / "package.json").read_text("utf-8"))["version"]
    if version != "6.5.438":
        raise ValueError("Review the PDF.js assets and licenses before updating the approved version.")
    assets = dist / version
    assets.mkdir()
    shutil.copy(pdfjs / "LICENSE", assets / "LICENSE_PDFJS")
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
            files = list((pdfjs / folder).glob(pattern))
            if not files:
                raise FileNotFoundError(f"Missing PDF.js asset: {folder}/{pattern}")
            for file in files:
                shutil.copy(file, target)

    worker = (pdfjs / "build/pdf.worker.mjs").read_text("utf-8")
    fonts = assets / "standard_fonts"
    shutil.copy(arimo / "LICENSE_FONT", fonts / "LICENSE_ARIMO")
    for style, name in FONTS.items():
        filename = f"Arimo-{style}.ttf"
        shutil.copy(arimo / name / f"Arimo_{name}.ttf", fonts / filename)
        worker = worker.replace(f"LiberationSans-{style}.ttf", filename)
    # File URLs cannot start a Blob module worker in Chromium. The dedicated
    # worker needs no module exports, so also make it usable as a classic script.
    notice = worker[: worker.index(";//")]
    script = subprocess.check_output(
        [
            shutil.which("esbuild") or "esbuild",
            "--format=iife",
            "--define:import.meta.url=self.location.href",
            f"--banner={notice}// Repackaged for panel-pdf with Arimo sans-serif fallback.",
        ],
        cwd=root,
        input=worker.encode("utf-8"),
    )
    (assets / "pdf.worker.js").write_bytes(script)


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        root = Path(self.root)
        subprocess.run(
            [shutil.which("npm") or "npm", "ci", "--ignore-scripts", "--omit=optional", "--no-audit"],
            cwd=root,
            check=True,
        )
        pdfjs = root / "node_modules/pdfjs-dist"
        dist = root / "src/panel_pdf/dist"
        if dist.exists():
            shutil.rmtree(dist)
        dist.mkdir()
        copy_assets(root, pdfjs, dist)
        bundle(root, pdfjs, dist)
