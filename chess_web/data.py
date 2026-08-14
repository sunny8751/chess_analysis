"""Data access + view-model assembly for chess_web routes.

Wraps `chess_core.store.load_games()` (raw PGN + `MoveData` rows) and CARA's
`GameSummaryService` into flask-friendly view models.

Why summaries are recomputed here rather than stored: `chess_core.store.save_game()`
persists only the `MoveData` rows into the PGN's `CARAAnalysisData` tag (that's
CARA's own on-disk format -- see store.py's docstring), not the derived
`GameSummary`. CARA's own desktop app recomputes the summary on load too
(`GameAnalysisController` calls `GameSummaryService.calculate_summary()` every
time a game is opened), so this matches upstream behavior. The computation
itself is pure Python aggregation over already-analyzed moves (no engine
calls), so it's cheap even across every game in the file.

game_id: the 0-based index of the game in the order `chess_core.store.load_games()`
returns it, i.e. file order in data/games.pgn (oldest analyzed game first,
since scripts/backfill.py only appends). Stable as long as games.pgn isn't
hand-edited/reordered.
"""

from __future__ import annotations

import re
import threading
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from chess_core import cara
from chess_core.cache import GameCache

cara.ensure_cara_on_path()

from app.services.game_summary_service import GameSummary, GameSummaryService  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
GAMES_PGN = REPO_ROOT / "data" / "games.pgn"

# The one player this whole app is built around -- see scripts/backfill.py's
# default --username, which is what populated data/games.pgn.
PLAYER_NAME = "sunny8751"

_raw_cache: Dict[str, Any] = {"mtime": None, "games": None}
_raw_cache_lock = threading.Lock()
_config: Optional[Dict[str, Any]] = None
_game_cache = GameCache(REPO_ROOT / "data" / "games_cache.sqlite3")


def _config_cached() -> Dict[str, Any]:
    global _config
    if _config is None:
        _config = cara.load_config()
    return _config


def _load_raw() -> List[Tuple[Any, Optional[List[Any]]]]:
    """(chess.pgn.Game, moves_or_None) pairs, cached in-process until data/games.pgn's
    mtime changes. Backed by _game_cache (chess_core.cache.GameCache), which persists
    per-game across restarts and only ever does new decode work for games it hasn't
    seen before -- see that module's docstring for why (games trickle in continuously,
    and a whole-file cache means every single new game busts everything).

    Guarded by _raw_cache_lock so a cold cache (e.g. right after a restart) triggers
    exactly one reload: waitress serves this from several worker threads, and without
    the lock every thread that sees a stale mtime at the same time would kick off its
    own full re-parse of every game in the file, all pounding _game_cache's single
    SQLite connection at once. That's not just wasted work -- with thousands of games,
    the pile-up was enough to peg every worker thread simultaneously and make the whole
    app (including golf_analysis, sharing the same process) unresponsive for minutes.
    """
    mtime = GAMES_PGN.stat().st_mtime if GAMES_PGN.exists() else None
    with _raw_cache_lock:
        if _raw_cache["mtime"] != mtime:
            _raw_cache["games"] = _load_raw_via_cache()
            _raw_cache["mtime"] = mtime
        return _raw_cache["games"]


def _load_raw_via_cache() -> List[Tuple[Any, Optional[List[Any]]]]:
    import chess.pgn

    from chess_core import store

    if not GAMES_PGN.exists():
        return []

    known = _game_cache.known_links()
    results: List[Tuple[Any, Optional[List[Any]]]] = []

    with GAMES_PGN.open("r", encoding="utf-8") as f:
        while True:
            pos = f.tell()
            headers = chess.pgn.read_headers(f)
            if headers is None:
                break
            link = headers.get("Link")

            cached = _game_cache.get(link) if link and link in known else None
            if cached is not None:
                results.append(cached)
                continue

            # Not cached (or no Link to key on) -- headers-only was cheap to peek at,
            # but we need the full game (movetext + decoded analysis) now, so rewind
            # and do the real parse.
            f.seek(pos)
            game, moves = store.load_one_game(f)
            if game is None:
                break
            if link:
                date = headers.get("Date") or headers.get("UTCDate") or ""
                _game_cache.put(link, date, game, moves)
            results.append((game, moves))

    return results


def all_games() -> List[Tuple[int, Any, Optional[List[Any]]]]:
    """(game_id, chess.pgn.Game, moves_or_None) for every game in file order."""
    return [(i, g, m) for i, (g, m) in enumerate(_load_raw())]


def get_game(game_id: int) -> Tuple[Optional[Any], Optional[List[Any]]]:
    """(chess.pgn.Game, moves) for one game_id, or (None, None) if out of range."""
    raw = _load_raw()
    if game_id < 0 or game_id >= len(raw):
        return None, None
    return raw[game_id]


def known_links() -> Set[str]:
    """Every stored game's chess.com [Link]. This is the same dedup key
    scripts/backfill.py uses to decide what it's already analyzed, so
    chess_web.pending can subtract it from a fresh chess.com fetch to find
    games that exist but aren't analyzed yet. Cheap -- headers are already in
    memory via _load_raw()'s mtime-keyed cache."""
    return {link for _, g, _ in all_games() if (link := g.headers.get("Link"))}


def latest_game_date() -> Optional[str]:
    """Newest "YYYY.MM.DD" Date across stored games, or None if there are none.
    Used as the `since_date` floor for incremental chess.com fetches so they
    pull one monthly archive instead of the full history."""
    dates = [d for _, g, _ in all_games() if (d := g.headers.get("Date") or g.headers.get("UTCDate"))]
    return max(dates) if dates else None


def build_summary(
    moves: List[Any], total_moves: int, game_result: Optional[str], link: Optional[str] = None
) -> GameSummary:
    """GameSummaryService.calculate_summary(), cached in _game_cache by `link` (a game's
    unique [Link] header) when given -- computing this is the single most expensive
    per-game operation in this app, and unlike the moves/analysis data it derives from,
    it never changes for a game once computed. Callers that don't have a stable link
    (there are none left in this codebase, but the parameter is optional for safety)
    just recompute every time, same as before this cache existed.
    """
    if link:
        cached = _game_cache.get_summary(link)
        if cached is not None:
            return cached
    summary = GameSummaryService(_config_cached()).calculate_summary(moves, total_moves, game_result)
    if link:
        _game_cache.put_summary(link, summary)
    return summary


# (attribute on a GameSummary/aggregate-totals stats object, display label, CSS color
# var) -- ordered best to worst so the color bar reads as a quality gradient
# left-to-right. Reuses the same good/warning/serious/critical + brilliant status
# palette as the move badges in game_detail.html (see app.py's _ASSESS_ICON) so
# colors mean the same thing everywhere in the app.
_QUALITY_SEGMENTS = (
    ("brilliant_moves", "Brilliant", "--brilliant"),
    ("best_moves", "Best", "--good"),
    ("good_moves", "Good", "--good"),
    ("book_moves", "Book", "--text-muted"),
    ("inaccuracies", "Inaccuracy", "--warning"),
    ("mistakes", "Mistake", "--serious"),
    ("misses", "Miss", "--serious"),
    ("blunders", "Blunder", "--critical"),
)


def build_quality_bar(counts: Mapping[str, int]) -> List[Dict[str, Any]]:
    """Segment list for the move-quality color bar (chess/stats.html's aggregate
    breakdown and game_detail.html's per-player summary), given a {segment_key: count}
    mapping -- see _QUALITY_SEGMENTS for the key/label/color order."""
    total_moves = sum(counts.values())
    max_count = max(counts.values(), default=0)
    return [{
        "key": key, "label": label, "color": color,
        "count": counts.get(key, 0),
        "pct": (counts.get(key, 0) / total_moves * 100) if total_moves else 0.0,
        "pct_of_max": (counts.get(key, 0) / max_count * 100) if max_count else 0.0,
    } for key, label, color in _QUALITY_SEGMENTS]


def quality_bar_for_stats(stats: Any) -> List[Dict[str, Any]]:
    """build_quality_bar() for a single player's GameSummary stats object (white_stats
    or black_stats), as opposed to totals aggregated across many games."""
    return build_quality_bar({key: getattr(stats, key) for key, _, _ in _QUALITY_SEGMENTS})


def _opening_for(moves: Optional[List[Any]]) -> Tuple[Optional[str], Optional[str]]:
    """Last (eco, opening_name) recorded across the move list -- MoveData.opening_name is
    set per-position as OpeningService recognizes book positions, so the last non-empty
    one is the deepest/most specific match, same logic player_stats_service.py uses.
    """
    for m in reversed(moves or []):
        if getattr(m, "opening_name", None):
            return (getattr(m, "eco", None) or None), m.opening_name
    return None, None


def player_side(headers: Mapping[str, str]) -> Optional[str]:
    """"white"/"black" if PLAYER_NAME played this game, else None."""
    if headers.get("White") == PLAYER_NAME:
        return "white"
    if headers.get("Black") == PLAYER_NAME:
        return "black"
    return None


def player_result(result: str, player_color: Optional[str]) -> Optional[str]:
    """PGN Result ("1-0"/"0-1"/"1/2-1/2"/"*") -> "win"/"loss"/"draw" from the
    tracked player's side, or None if they're not in this game or it's unfinished."""
    if player_color is None or result not in ("1-0", "0-1", "1/2-1/2"):
        return None
    if result == "1/2-1/2":
        return "draw"
    white_won = result == "1-0"
    return "win" if (white_won == (player_color == "white")) else "loss"


_TERMINATION_RE = re.compile(r"\bwon (?:by|on)\s+(.+)$|\bdrawn by\s+(.+)$", re.IGNORECASE)


def termination_reason(headers: Mapping[str, str]) -> Optional[str]:
    """Short human label for how the game ended (e.g. "Resignation", "Time",
    "Checkmate", "Agreement"), parsed from chess.com's Termination header
    (e.g. "PLAYER won by resignation", "PLAYER won on time", "Game drawn by
    agreement"). Falls back to the raw header text if it doesn't match that
    shape, or None if there's no Termination header at all."""
    text = headers.get("Termination")
    if not text:
        return None
    m = _TERMINATION_RE.search(text)
    if not m:
        return text
    reason = (m.group(1) or m.group(2) or "").strip().rstrip(".")
    return reason[:1].upper() + reason[1:] if reason else text


# Keyed on (mtime, limit, offset) -> rows; cleared wholesale whenever games.pgn's
# mtime changes (a new page combo is a cheap recompute -- see build_summary's own
# _game_cache for what actually makes that recompute fast: per-game GameSummary
# caching means only genuinely new games in that page's slice cost anything).
_rows_cache: Dict[Tuple[Any, Optional[int], int], List[Dict[str, Any]]] = {}
_rows_cache_mtime: Optional[float] = None


def game_list_rows(limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
    """One page of rows from data/games.pgn, newest first, for the /games list (and
    its infinite-scroll API). `offset`/`limit` page through the full history newest-
    first; pass no `limit` for everything. Cached per (mtime, limit, offset).
    """
    global _rows_cache_mtime
    mtime = GAMES_PGN.stat().st_mtime if GAMES_PGN.exists() else None
    if mtime != _rows_cache_mtime:
        _rows_cache.clear()
        _rows_cache_mtime = mtime

    key = (mtime, limit, offset)
    if key not in _rows_cache:
        _rows_cache[key] = _compute_game_list_rows(limit, offset)
    return _rows_cache[key]


def _compute_game_list_rows(limit: Optional[int], offset: int) -> List[Dict[str, Any]]:
    """Building a row means computing a full GameSummary, which stops being "cheap
    across every game" once the history is thousands of games long -- so only the
    games actually in this page's [offset : offset+limit] slice get summarized.
    Sorting by date to find that slice is cheap (headers already in memory via
    all_games()); it's the summary that's expensive, not the sort.
    """
    games = sorted(
        all_games(), key=lambda t: t[1].headers.get("Date") or t[1].headers.get("UTCDate") or "", reverse=True
    )
    games = games[offset : offset + limit] if limit is not None else games[offset:]

    rows = [build_list_row(game_id, game, moves) for game_id, game, moves in games]
    rows.sort(key=lambda r: (r["date"], r["game_id"]), reverse=True)
    return rows


def build_list_row(game_id: Optional[int], game: Any, moves: Optional[List[Any]]) -> Dict[str, Any]:
    """One /games table row for a game. `moves` None means "not analyzed yet" --
    accuracies stay None and the opening falls back to the PGN's own ECO header,
    which is all a chess.com PGN carries before Stockfish has seen it. `game_id`
    is None for games that aren't in data/games.pgn at all (see chess_web.pending),
    which the row template uses to skip the link to a detail page that can't
    exist yet.
    """
    h = game.headers
    result = h.get("Result", "*")
    white = h.get("White", "?")
    black = h.get("Black", "?")

    row: Dict[str, Any] = {
        "game_id": game_id,
        "date": h.get("Date") or h.get("UTCDate") or "",
        "white": white,
        "black": black,
        "result": result,
        "time_control": h.get("TimeControl", ""),
        "analyzed": moves is not None,
        "white_accuracy": None,
        "black_accuracy": None,
    }

    if moves:
        eco, name = _opening_for(moves)
        summary = build_summary(moves, len(moves), result, link=h.get("Link"))
        row["white_accuracy"] = summary.white_stats.accuracy
        row["black_accuracy"] = summary.black_stats.accuracy
    else:
        eco, name = h.get("ECO") or None, None
    row["eco"] = eco
    row["opening_name"] = name

    if white == PLAYER_NAME:
        row["player_color"], row["opponent"] = "white", black
    elif black == PLAYER_NAME:
        row["player_color"], row["opponent"] = "black", white
    else:
        row["player_color"], row["opponent"] = None, None

    row["player_result"] = player_result(result, row["player_color"])
    row["player_accuracy"] = (
        row["white_accuracy"] if row["player_color"] == "white"
        else row["black_accuracy"] if row["player_color"] == "black"
        else None
    )
    return row


_NON_BEST_ASSESSMENTS = ("Inaccuracy", "Mistake", "Miss", "Blunder")


def opening_mistakes(eco: str, name: str, player_name: str = PLAYER_NAME) -> List[Dict[str, Any]]:
    """`player_name`'s non-best moves (inaccuracy/mistake/miss/blunder) during the
    opening phase of every analyzed game whose (eco, opening_name) -- with the same
    "Unknown"/"Unknown opening" fallback aggregate_stats' most-played table uses --
    matches the given key. Feeds chess_web.opening_review's per-opening AI writeup.
    """
    out: List[Dict[str, Any]] = []
    for game_id, game, moves in all_games():
        if not moves:
            continue
        h = game.headers
        white, black, result = h.get("White"), h.get("Black"), h.get("Result", "*")
        if player_name not in (white, black):
            continue
        is_white = white == player_name
        g_eco, g_name = _opening_for(moves)
        if (g_eco or "Unknown", g_name or "Unknown opening") != (eco, name):
            continue

        summary = build_summary(moves, len(moves), result, link=h.get("Link"))
        opening_end = summary.opening_end
        opponent = black if is_white else white
        date = h.get("Date") or h.get("UTCDate") or ""

        for m in moves:
            if m.move_number > opening_end:
                break
            san = m.white_move if is_white else m.black_move
            assess = m.assess_white if is_white else m.assess_black
            if not san or assess not in _NON_BEST_ASSESSMENTS:
                continue
            out.append({
                "game_id": game_id, "date": date, "opponent": opponent,
                "move_number": m.move_number, "is_white": is_white,
                "san": san, "assess": assess,
                "cpl": m.cpl_white if is_white else m.cpl_black,
                "best": m.best_white if is_white else m.best_black,
            })
    return out


def game_mistakes(game_id: int, player_name: str = PLAYER_NAME) -> List[Dict[str, Any]]:
    """`player_name`'s non-best moves (inaccuracy/mistake/miss/blunder) across the whole
    of one game (no opening-phase cutoff, unlike opening_mistakes). Feeds
    chess_web.game_review's per-game "Review My Errors" lesson, which also needs each
    mistake's pre-move FEN to render a board -- not present on MoveData itself, so it's
    pulled from chess_core.analyze.extract_moves (the same helper chess_web.explain uses).
    """
    from chess_core.analyze import extract_moves

    game, moves = get_game(game_id)
    if game is None or not moves:
        return []
    h = game.headers
    white, black = h.get("White"), h.get("Black")
    if player_name not in (white, black):
        return []
    is_white = white == player_name

    fen_before_by_key = {
        (mi.move_number, mi.is_white_move): mi.fen_before for mi in extract_moves(game)
    }

    out: List[Dict[str, Any]] = []
    for m in moves:
        san = m.white_move if is_white else m.black_move
        assess = m.assess_white if is_white else m.assess_black
        if not san or assess not in _NON_BEST_ASSESSMENTS:
            continue
        fen_before = fen_before_by_key.get((m.move_number, is_white))
        if fen_before is None:
            continue
        out.append({
            "move_number": m.move_number, "is_white": is_white,
            "san": san, "assess": assess,
            "cpl": m.cpl_white if is_white else m.cpl_black,
            "best": m.best_white if is_white else m.best_black,
            "best2": m.best_white_2 if is_white else m.best_black_2,
            "best3": m.best_white_3 if is_white else m.best_black_3,
            "fen_before": fen_before,
        })
    return out


_stats_cache: Dict[str, Any] = {"key": None, "stats": None}


def aggregate_stats(player_name: str = PLAYER_NAME) -> Dict[str, Any]:
    """Aggregate PlayerStatistics/PhaseStatistics across every analyzed game featuring
    `player_name`, for the /stats page. Cached until data/games.pgn's mtime changes,
    same pattern as _load_raw() -- recomputing a GameSummary for the full history on
    every request stopped being "plenty fast" once that history grew past a few
    hundred games (see the docstring this replaced for the original, now-stale claim).
    """
    mtime = GAMES_PGN.stat().st_mtime if GAMES_PGN.exists() else None
    cache_key = (mtime, player_name)
    if _stats_cache["key"] != cache_key:
        _stats_cache["stats"] = _compute_aggregate_stats(player_name)
        _stats_cache["key"] = cache_key
    return _stats_cache["stats"]


def _compute_aggregate_stats(player_name: str) -> Dict[str, Any]:
    per_game: List[Dict[str, Any]] = []
    for game_id, game, moves in all_games():
        if not moves:
            continue
        h = game.headers
        white, black, result = h.get("White"), h.get("Black"), h.get("Result", "*")
        if player_name not in (white, black):
            continue
        is_white = white == player_name

        summary = build_summary(moves, len(moves), result, link=h.get("Link"))
        stats = summary.white_stats if is_white else summary.black_stats
        phase = {
            "opening": summary.white_opening if is_white else summary.black_opening,
            "middlegame": summary.white_middlegame if is_white else summary.black_middlegame,
            "endgame": summary.white_endgame if is_white else summary.black_endgame,
        }
        eco, name = _opening_for(moves)

        if is_white:
            outcome = "win" if result == "1-0" else "loss" if result == "0-1" else "draw"
        else:
            outcome = "win" if result == "0-1" else "loss" if result == "1-0" else "draw"

        per_game.append({
            "game_id": game_id,
            "date": h.get("Date") or h.get("UTCDate") or "",
            "opponent": black if is_white else white,
            "is_white": is_white,
            "stats": stats,
            "phase": phase,
            "eco": eco,
            "opening_name": name,
            "outcome": outcome,
        })

    per_game.sort(key=lambda g: (g["date"], g["game_id"]))

    total = len(per_game)
    wins = sum(1 for g in per_game if g["outcome"] == "win")
    losses = sum(1 for g in per_game if g["outcome"] == "loss")
    draws = sum(1 for g in per_game if g["outcome"] == "draw")
    avg_accuracy = sum(g["stats"].accuracy for g in per_game) / total if total else 0.0
    avg_cpl = sum(g["stats"].average_cpl for g in per_game) / total if total else 0.0
    avg_elo = sum(g["stats"].estimated_elo for g in per_game) / total if total else 0.0
    avg_blunder_rate = sum(g["stats"].blunder_rate for g in per_game) / total if total else 0.0

    quality_totals: Counter = Counter()
    for g in per_game:
        s = g["stats"]
        for key, _, _ in _QUALITY_SEGMENTS:
            quality_totals[key] += getattr(s, key)

    quality_bar = build_quality_bar(quality_totals)

    def phase_avg(phase_key: str) -> Optional[float]:
        vals = [g["phase"][phase_key].accuracy for g in per_game if g["phase"][phase_key].moves > 0]
        return sum(vals) / len(vals) if vals else None

    phase_perf = {p: phase_avg(p) for p in ("opening", "middlegame", "endgame")}

    opening_counts: Counter = Counter()
    opening_acc: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    for g in per_game:
        key = (g["eco"] or "Unknown", g["opening_name"] or "Unknown opening")
        opening_counts[key] += 1
        opening_acc[key].append(g["stats"].accuracy)

    def opening_row(key: Tuple[str, str]) -> Dict[str, Any]:
        accs = opening_acc[key]
        return {
            "eco": key[0], "name": key[1],
            "games": opening_counts[key],
            "avg_accuracy": sum(accs) / len(accs),
        }

    most_played = [opening_row(k) for k, _ in
                   sorted(opening_counts.items(), key=lambda kv: kv[1], reverse=True)[:8]]

    repeat_openings = [k for k in opening_counts if opening_counts[k] >= 2]
    repeat_openings.sort(key=lambda k: sum(opening_acc[k]) / len(opening_acc[k]), reverse=True)
    best_performing = [opening_row(k) for k in repeat_openings[:8]]

    trend = [{
        "date": g["date"], "game_id": g["game_id"], "opponent": g["opponent"],
        "accuracy": g["stats"].accuracy, "cpl": g["stats"].average_cpl,
        "blunder_rate": g["stats"].blunder_rate,
    } for g in per_game]

    return {
        "player_name": player_name,
        "total_games": total, "wins": wins, "losses": losses, "draws": draws,
        "avg_accuracy": avg_accuracy, "avg_cpl": avg_cpl, "avg_elo": avg_elo,
        "avg_blunder_rate": avg_blunder_rate,
        "quality_totals": dict(quality_totals),
        "quality_bar": quality_bar,
        "phase_perf": phase_perf,
        "most_played_openings": most_played,
        "best_performing_openings": best_performing,
        "trend": trend,
    }
