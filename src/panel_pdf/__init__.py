from importlib.metadata import version

from .viewer import PDFViewer

__version__ = version("panel-pdf")
__all__ = ["PDFViewer"]
