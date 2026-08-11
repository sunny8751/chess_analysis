"""Shared live-Stockfish singleton for on-demand (not pre-computed) analysis.

Both `chess_web.explain` ("Explain this move") and `chess_web.sandbox`
("Try moves") need to run Stockfish against one-off positions at request
time. They share the single `Engine` process started here -- guarded by
`_engine_lock` -- rather than each starting its own, so the lightweight VM
this app runs on never has two Stockfish processes competing for CPU.
"""

from __future__ import annotations

import threading
from typing import Optional

from chess_core import cara
from chess_core.engine import Engine

_engine: Optional[Engine] = None
_engine_lock = threading.Lock()


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = Engine(cara.stockfish_default_path(), threads=2, multipv=1, identifier="live")
        _engine.start()
    return _engine
