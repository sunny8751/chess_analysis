"""SQLite-backed per-game cache, keyed on each game's unique [Link] header.

data/games.pgn stores each game's engine analysis gzip+base64-encoded inside
a PGN header tag; decoding that tag (chess_core.store.load_one_game) and then
aggregating it into a GameSummary (chess_web.data.build_summary) both cost
real per-game time -- cheap for one game, not cheap across thousands. That
work never changes for a game once it's been analyzed (CARAAnalysisData is
written once by backfill.py and never edited in place), so this caches the
decoded (chess.pgn.Game, moves) pair and the computed GameSummary per Link in
SQLite, invalidated per-row rather than by whole-file mtime the way
chess_web/data.py's in-memory caches are. That matters because games trickle
in continuously (every backfill run appends a handful); a whole-file-mtime
cache throws away everything on every single append, while this only ever
does new work for the games that are actually new. A game that's already
cached costs a SQLite lookup and an unpickle; only genuinely new games pay
the decode/aggregate cost, and only once, ever (including across process
restarts, since this lives on disk).
"""

from __future__ import annotations

import pickle
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# chess.pgn.Game/GameNode pickles as a chain with roughly one recursive
# pickle frame per ply. The default limit (1000) is already too low for our
# longest real game (206 plies needs ~1038 on CPython 3.9 -- newer
# interpreters have lighter frames and don't hit this, which is why this
# only ever surfaced in prod) and only gets tighter as longer games get
# backfilled, so raise it generously once here rather than per-call.
if sys.getrecursionlimit() < 10000:
    sys.setrecursionlimit(10000)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    link TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    game_blob BLOB NOT NULL,
    moves_blob BLOB
);
CREATE INDEX IF NOT EXISTS idx_games_date ON games(date);

CREATE TABLE IF NOT EXISTS summaries (
    link TEXT PRIMARY KEY,
    summary_blob BLOB NOT NULL
);
"""


class GameCache:
    """One row per analyzed game, keyed on its chess.com [Link]. Thread-safe
    (waitress serves requests from a small thread pool); a single lock around
    every statement is more than enough for a personal-scale dataset where
    writes only happen for genuinely new games.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def known_links(self) -> set:
        """Every Link already cached -- cheap, no blob deserialization."""
        with self._lock:
            return {row[0] for row in self._conn.execute("SELECT link FROM games")}

    def get(self, link: str) -> Optional[Tuple[Any, Any]]:
        """(game, moves) for a cached Link, or None if not cached."""
        with self._lock:
            row = self._conn.execute("SELECT game_blob, moves_blob FROM games WHERE link = ?", (link,)).fetchone()
        if row is None:
            return None
        game_blob, moves_blob = row
        game = pickle.loads(game_blob)
        moves = pickle.loads(moves_blob) if moves_blob is not None else None
        return game, moves

    def put(self, link: str, date: str, game: Any, moves: Any) -> None:
        """Cache a newly-decoded (game, moves) pair."""
        game_blob = pickle.dumps(game, protocol=pickle.HIGHEST_PROTOCOL)
        moves_blob = pickle.dumps(moves, protocol=pickle.HIGHEST_PROTOCOL) if moves is not None else None
        with self._lock:
            self._conn.execute(
                "INSERT INTO games (link, date, game_blob, moves_blob) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(link) DO UPDATE SET date=excluded.date, game_blob=excluded.game_blob, "
                "moves_blob=excluded.moves_blob",
                (link, date, game_blob, moves_blob),
            )
            self._conn.commit()

    def get_summary(self, link: str) -> Optional[Any]:
        with self._lock:
            row = self._conn.execute("SELECT summary_blob FROM summaries WHERE link = ?", (link,)).fetchone()
        return pickle.loads(row[0]) if row else None

    def put_summary(self, link: str, summary: Any) -> None:
        blob = pickle.dumps(summary, protocol=pickle.HIGHEST_PROTOCOL)
        with self._lock:
            self._conn.execute(
                "INSERT INTO summaries (link, summary_blob) VALUES (?, ?) "
                "ON CONFLICT(link) DO UPDATE SET summary_blob=excluded.summary_blob",
                (link, blob),
            )
            self._conn.commit()
