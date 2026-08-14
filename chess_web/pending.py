"""Games that exist on chess.com but aren't in data/games.pgn yet.

Engine analysis runs on a Mac (scripts/watch.py), not on the box serving this
app -- see README's "Why analysis runs locally". So there's always a window
between "played the game" and "analysis rsynced over" where a game is real but
invisible here. This module closes that window for the games list: it asks
chess.com directly for the current month's games, subtracts the ones already
analyzed, and returns the rest as ordinary list rows with no accuracy or
opening name. Pulling down on /games refreshes them.

Cost of one fetch is two HTTP requests -- the archive index plus the single
monthly archive that `since_date` narrows to (chess.com filters archives at
month granularity), roughly 700KB and half a second. That's cheap enough to do
on a page load, but not so cheap it should happen once per waitress worker
thread, hence the TTL cache below.

Everything here fails closed: a chess.com outage, a rate limit, or a malformed
PGN yields an empty list and a log line, never a broken games list. The
analyzed games in data/games.pgn are the source of truth; this is a bonus view
on top of them.
"""

from __future__ import annotations

import datetime
import io
import logging
import threading
import time
from typing import Any, Dict, List

from chess_core import cara

from chess_web import data as D

cara.ensure_cara_on_path()

from app.services.online_import_service import OnlineImportService  # noqa: E402

log = logging.getLogger(__name__)

# How long a fetch is reused for. chess.com serves the archive with
# `cache-control: max-age=5`, so anything above a few seconds is polite; a
# minute keeps ordinary page loads off the network entirely given games arrive
# a handful of times an hour at most.
_TTL_SECONDS = 60.0

# Floor on refetching even when the caller asks for it explicitly (a pull-down).
# Matches chess.com's own declared freshness, so hammering the gesture can't
# turn into a request per pull.
_FORCE_FLOOR_SECONDS = 5.0

_lock = threading.Lock()
_cache: Dict[str, Any] = {"at": None, "rows": []}


def fetch_pending_rows(force: bool = False) -> List[Dict[str, Any]]:
    """Rows for chess.com games not yet in data/games.pgn, newest first.

    `force` bypasses the TTL (down to _FORCE_FLOOR_SECONDS) for an explicit
    user-initiated refresh. Returns [] on any failure.
    """
    now = _now()
    with _lock:
        at = _cache["at"]
        if at is not None and (now - at) < (_FORCE_FLOOR_SECONDS if force else _TTL_SECONDS):
            # Re-filter rather than return as-is: analysis for one of these may
            # have rsynced in since the fetch, and a game that's now on disk must
            # stop being advertised as pending even mid-TTL.
            return _drop_analyzed(_cache["rows"])

        try:
            rows = _fetch_uncached()
        except Exception as exc:  # noqa: BLE001 - deliberately broad, see module docstring
            log.warning("pending games fetch failed, showing analyzed games only: %s", exc)
            rows = []

        _cache["at"] = now
        _cache["rows"] = rows
        return rows


def invalidate() -> None:
    """Drop the cached fetch. Called after new analysis lands so a game doesn't
    linger as "pending" once it's actually in data/games.pgn."""
    with _lock:
        _cache["at"] = None
        _cache["rows"] = []


def _drop_analyzed(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    known = D.known_links()
    return [r for r in rows if r["link"] not in known]


def _fetch_uncached() -> List[Dict[str, Any]]:
    import chess.pgn

    ok, message, pgn_list = OnlineImportService.import_chesscom_games(
        D.PLAYER_NAME,
        since_date=_since_date(),
        request_delay_onerror_seconds=1.0,
        request_retry_limit=2,
    )
    if not ok:
        log.warning("chess.com import failed: %s", message)
        return []

    known = D.known_links()
    rows: List[Dict[str, Any]] = []
    for pgn_text in pgn_list:
        game = chess.pgn.read_game(io.StringIO(pgn_text))
        if game is None:
            continue
        link = game.headers.get("Link")
        if not link or link in known:
            continue
        # game_id None marks this as "not in games.pgn" -- the row template uses
        # it to skip linking to a detail page that doesn't exist yet.
        row = D.build_list_row(None, game, None)
        row["pending"] = True
        row["link"] = link
        rows.append(row)

    rows.sort(key=lambda r: r["date"], reverse=True)
    return rows


def _since_date() -> datetime.datetime:
    """Floor for the chess.com fetch: the newest game already analyzed, or the
    start of the current month when there's nothing on disk to go from (which
    would otherwise pull the entire history)."""
    latest = D.latest_game_date()
    if latest:
        try:
            return datetime.datetime.strptime(latest, "%Y.%m.%d")
        except ValueError:
            log.warning("unparseable newest Date header %r, falling back to this month", latest)
    return datetime.datetime.now().replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )


def _now() -> float:
    return time.monotonic()
