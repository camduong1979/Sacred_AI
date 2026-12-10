"""Backward-compatible facade for Sacred AI Co-pilot Brain Server (Smart Hybrid)."""

from __future__ import annotations

import sys
import threading
from typing import Any

from sacred_brain.cli import main as cli_main
from sacred_brain.guide import GUIDES, GuideManager, _parse_entry_line, parse_guide_markdown
from sacred_brain.llm_client import (
    DECISION_SCHEMA,
    SYSTEM_PROMPT,
    LLMClient,
    query_ollama,
)
from sacred_brain.pipe_io import PIPE_NAME, read_frame, write_frame
from sacred_brain.server import BrainWorker as _CoreBrainWorker
from sacred_brain.server import handle_client as _core_handle_client
from sacred_brain.server import run_server as _core_run_server
from sacred_brain.tactical_context import (
    detect_enemy_kinds,
    decide_loot,
    rank_abilities_from_guide,
    try_fast_combat_decision,
)


class BrainWorker(_CoreBrainWorker):
    """Compatibility wrapper honoring module-level patches on llm_brain_server."""

    def __init__(
        self,
        pipe_handle: Any,
        write_lock: threading.Lock,
        url: str,
        model: str,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("guides", GUIDES)
        kwargs.setdefault(
            "query_combat_fn",
            lambda u, m, s, g, lc, rec: query_ollama(u, m, s, g, lc, rec),
        )
        kwargs.setdefault("write_frame_fn", lambda p, c, l: write_frame(p, c, l))
        super().__init__(pipe_handle, write_lock, url, model, **kwargs)


def warmup_ollama(url: str, model: str) -> None:
    LLMClient(backend="ollama", url=url, model=model).warmup()


def handle_client(handle: Any, url: str, model: str) -> None:
    _core_handle_client(
        handle,
        url=url,
        model=model,
        guides=GUIDES,
        worker_cls=BrainWorker,
        write_frame_fn=lambda p, c, l: write_frame(p, c, l),
    )


def run_server(url: str, model: str) -> None:
    _core_run_server(url=url, model=model, backend="ollama")


__all__ = [
    "BrainWorker",
    "DECISION_SCHEMA",
    "GUIDES",
    "GuideManager",
    "PIPE_NAME",
    "SYSTEM_PROMPT",
    "_parse_entry_line",
    "decide_loot",
    "detect_enemy_kinds",
    "handle_client",
    "parse_guide_markdown",
    "query_ollama",
    "rank_abilities_from_guide",
    "read_frame",
    "run_server",
    "try_fast_combat_decision",
    "warmup_ollama",
    "write_frame",
]


if __name__ == "__main__":
    sys.exit(cli_main())
