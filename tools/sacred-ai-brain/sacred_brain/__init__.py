"""Modular Smart Hybrid Tactical Brain package for Sacred AI Co-pilot."""

from .guide import GUIDES, GuideManager, parse_guide_markdown
from .pipe_io import PIPE_NAME, read_frame, serve_named_pipe, write_frame

__all__ = [
    "GUIDES",
    "GuideManager",
    "PIPE_NAME",
    "parse_guide_markdown",
    "read_frame",
    "serve_named_pipe",
    "write_frame",
]
