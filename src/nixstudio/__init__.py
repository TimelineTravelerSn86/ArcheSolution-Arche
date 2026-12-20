"""Nix Studio: an interactive, browser-based workbench for learning Nix, NixOS and flakes.

An application built on the ``arche`` engine. ``arche`` never imports this package.
"""

from nixstudio._meta import NAME, VERSION

__version__ = VERSION
__all__ = ["NAME", "VERSION"]
