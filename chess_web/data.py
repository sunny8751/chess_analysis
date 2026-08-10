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

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from chess_core import cara

cara.ensure_cara_on_path()

from app.services.game_summary_service import GameSummary, GameSummaryService  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
GAMES_PGN = REPO_ROOT / "data" / "games.pgn"

# The one player this whole app is built around -- see scripts/backfill.py's
# default --username, which is what populated data/games.pgn.
PLAYER_NAME = "sunny8751"

_raw_cache: Dict[str, Any] = {"mtime": None, "games": None}
_config: Optional[Dict[str, Any]] = None


def _config_cached() -> Dict[str, Any]:
    global _config
    if _config is None:
        _config = cara.load_config()
    return _config


def _load_raw() -> List[Tuple[Any, Optional[List[Any]]]]:
    """(chess.pgn.Game, moves_or_None) pairs, cached until data/games.pgn's mtime changes."""
    from chess_core import store

    mtime = GAMES_PGN.stat().st_mtime if GAMES_PGN.exists() else None
    if _raw_cache["mtime"] != mtime:
        _raw_cache["games"] = store.load_games(GAMES_PGN)
        _raw_cache["mtime"] = mtime
    return _raw_cache["games"]


def all_games() -> List[Tuple[int, Any, Optional[List[Any]]]]:
    """(game_id, chess.pgn.Game, moves_or_None) for every game in file order."""
    return [(i, g, m) for i, (g, m) in enumerate(_load_raw())]


def get_game(game_id: int) -> Tuple[Optional[Any], Optional[List[Any]]]:
    """(chess.pgn.Game, moves) for one game_id, or (None, None) if out of range."""
    raw = _load_raw()
    if game_id < 0 or game_id >= len(raw):
        return None, None
    return raw[game_id]


def build_summary(moves: List[Any], total_moves: int, game_result: Optional[str]) -> GameSummary:
    return GameSummaryService(_config_cached()).calculate_summary(moves, total_moves, game_result)


def _opening_for(moves: Optional[List[Any]]) -> Tuple[Optional[str], Optional[str]]:
    """Last (eco, opening_name) recorded across the move list -- MoveData.opening_name is
    set per-position as OpeningService recognizes book positions, so the last non-empty
    one is the deepest/most specific match, same logic player_stats_service.py uses.
    """
    for m in reversed(moves or []):
        if getattr(m, "opening_name", None):
            return (getattr(m, "eco", None) or None), m.opening_name
    return None, None


def _player_result(result: str, player_color: Optional[str]) -> Optional[str]:
    """PGN Result ("1-0"/"0-1"/"1/2-1/2"/"*") -> "win"/"loss"/"draw" from the
    tracked player's side, or None if they're not in this game or it's unfinished."""
    if player_color is None or result not in ("1-0", "0-1", "1/2-1/2"):
        return None
    if result == "1/2-1/2":
        return "draw"
    white_won = result == "1-0"
    return "win" if (white_won == (player_color == "white")) else "loss"


def game_list_rows() -> List[Dict[str, Any]]:
    """One row per game in data/games.pgn, newest first, for the /games list page."""
    rows: List[Dict[str, Any]] = []
    for game_id, game, moves in all_games():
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
            summary = build_summary(moves, len(moves), result)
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

        row["player_result"] = _player_result(result, row["player_color"])

        rows.append(row)

    rows.sort(key=lambda r: (r["date"], r["game_id"]), reverse=True)
    return rows


def aggregate_stats(player_name: str = PLAYER_NAME) -> Dict[str, Any]:
    """Aggregate PlayerStatistics/PhaseStatistics across every analyzed game featuring
    `player_name`, for the /stats page.

    Deliberately NOT calling CARA's own `PlayerStatsService.aggregate_player_statistics()`:
    that method farms games out to a `ProcessPoolExecutor` and expects a `GameController`
    / `DatabaseModel` (CARA's in-app SQLite-ish game database abstraction) that this
    flat-PGN, no-desktop-app project doesn't have. Building the aggregate directly from
    `GameSummaryService.calculate_summary()` per game (same primitive
    `_process_game_for_stats()` uses internally) is simpler and plenty fast for a personal
    dataset of a few dozen games -- see the top-level report for the full rationale.
    """
    per_game: List[Dict[str, Any]] = []
    for game_id, game, moves in all_games():
        if not moves:
            continue
        h = game.headers
        white, black, result = h.get("White"), h.get("Black"), h.get("Result", "*")
        if player_name not in (white, black):
            continue
        is_white = white == player_name

        summary = build_summary(moves, len(moves), result)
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

    quality_totals: Counter = Counter()
    for g in per_game:
        s = g["stats"]
        quality_totals["book_moves"] += s.book_moves
        quality_totals["brilliant_moves"] += s.brilliant_moves
        quality_totals["best_moves"] += s.best_moves
        quality_totals["good_moves"] += s.good_moves
        quality_totals["inaccuracies"] += s.inaccuracies
        quality_totals["mistakes"] += s.mistakes
        quality_totals["misses"] += s.misses
        quality_totals["blunders"] += s.blunders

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
    } for g in per_game]

    return {
        "player_name": player_name,
        "total_games": total, "wins": wins, "losses": losses, "draws": draws,
        "avg_accuracy": avg_accuracy, "avg_cpl": avg_cpl, "avg_elo": avg_elo,
        "quality_totals": dict(quality_totals),
        "phase_perf": phase_perf,
        "most_played_openings": most_played,
        "best_performing_openings": best_performing,
        "trend": trend,
    }
