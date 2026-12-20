"""Import and export formats. Each is a ``NotebookFormat``; ``builtin_formats`` lists them."""

from nixstudio.notebooks.formats.ipynb import IpynbFormat
from nixstudio.notebooks.formats.native import NativeFormat
from nixstudio.notebooks.formats.nixfile import NixFileFormat
from nixstudio.notebooks.protocols import NotebookFormat


def builtin_formats() -> tuple[NotebookFormat, ...]:
    return (IpynbFormat(), NativeFormat(), NixFileFormat())


__all__ = ["IpynbFormat", "NativeFormat", "NixFileFormat", "builtin_formats"]
