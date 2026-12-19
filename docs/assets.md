# Third-party assets

The wheel contains a browser bundle and a separate worker built from **pdfjs-dist 6.5.438**. The build takes the text layer and rotation rules from the viewer stylesheet. Panel serves the stylesheet inside each component's shadow root and serves the worker and data files from the same origin. The build wraps the worker as a standalone script so inline notebooks and HTML files can start it from a Blob URL. The viewer revokes this URL when it closes the document.

Inline output includes the asset notices and supplies fonts, CMaps and decoders from memory. PDF.js disables ICC color management without worker fetches. Use a served viewer for color-sensitive documents.

## Redistribution

Keep these notices with the files under `panel_pdf/dist`. The npm lock pins the source archives and their integrity hashes. The Hatch hook copies only the following resources:

| Resource | Terms and notice |
| --- | --- |
| PDF.js core, viewer, stylesheet and worker | Apache-2.0, Mozilla notices and `LICENSE_PDFJS` |
| Packed Adobe CMaps | BSD-style terms in `cmaps/LICENSE` |
| CGATS001Compat-v2-micro ICC profile | CC0, `iccs/LICENSE` |
| Foxit Type 1 fonts | PDFium BSD terms, `standard_fonts/LICENSE_FOXIT` |
| Arimo regular, bold, italic and bold italic from @expo-google-fonts/arimo 0.4.3 | SIL OFL 1.1, `standard_fonts/LICENSE_ARIMO` |
| JBIG2, OpenJPEG and QCMS decoders, including the JBIG2 and OpenJPEG JavaScript fallbacks | BSD, Apache-2.0 and MIT-style terms as applicable. Keep each decoder's `wasm/LICENSE_*` and `wasm/LICENSE_PDFJS_*` notices. |

The worker uses Arimo instead of the GPL-licensed Liberation Sans files from PDF.js. For all four faces, the tests compare printable ASCII widths with Helvetica's to within 0.001 em after rounding. Other scripts and fonts can differ. The wheel omits the scripting sandbox, QuickJS, the renderer worker and the rest of the upstream viewer UI.

## Updating PDF.js

Dependabot checks npm weekly. For a security fix, review the [PDF.js advisories](https://github.com/mozilla/pdf.js/security/advisories) without waiting for a scheduled update. Check the upstream licenses and asset list before changing the approved version in `hatch_build.py`. Update both npm files, rebuild from the sdist and run the installed-wheel tests. Check that the worker and core versions match, the text layer still aligns and no external requests are made. Before the first release, configure trusted publishing for the GitHub `pypi` environment and enable required reviewers. Publish patches by tagging the tested commit.
