from importlib.metadata import version

from .viewer import Highlight, PDFViewer

__version__ = version("panel-pdf")
__all__ = ["Highlight", "PDFViewer"]
