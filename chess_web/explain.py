"""On-demand "why was this move good/bad" commentary for one ply of one game.

Deliberately *not* computed up front for every move of every game -- that
would multiply live Stockfish time across the whole dataset for something the
user only looks at occasionally. Instead this module drives a lazily-started
engine singleton to analyze just the one position the user is looking at
(plus, when the move played wasn't the engine's top choice, the position it
actually led to), converts those principal variations to SAN, and hands them
to `chess_web.ai_chat.build_explain_prompt` + the existing `ai_chat.chat()`
for the actual natural-language writeup -- no new Claude-calling code here.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Tuple

import chess

from chess_core import cara
from chess_core.analyze import extract_moves
from chess_core.engine import Engine

from chess_web import ai_chat
from chess_web import data as D

_BEST_ASSESSMENTS = ("Best Move", "Book Move")
_DEPTH = 15
_MOVETIME = 600
_PV_LIMIT = 8
_TIMEOUT_S = 15.0

_engine: Optional[Engine] = None
_engine_lock = threading.Lock()

# Keyed by (games.pgn mtime, game_id, ply). _prompt_cache holds the assembled system
# prompt (grounded in that ply's engine PVs) so a follow-up chat about an explanation
# doesn't have to re-run Stockfish; _explanation_cache holds the initial writeup.
_prompt_cache: dict = {}
_explanation_cache: dict = {}


def _get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = Engine(cara.stockfish_default_path(), threads=2, multipv=1, identifier="explain")
        _engine.start()
    return _engine


def _pv_to_san(fen: str, pv_uci_moves: List[str], max_plies: int) -> List[str]:
    """UCI move strings from a `pv ...` line -> SAN, stopping at the first
    illegal/empty move (e.g. a mate line's trailing "(none)")."""
    board = chess.Board(fen)
    sans: List[str] = []
    for uci in pv_uci_moves[:max_plies]:
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            break
        if move not in board.legal_moves:
            break
        sans.append(board.san(move))
        board.push(move)
    return sans


def _pv_uci_list(result) -> List[str]:
    """AnalysisResult -> its PV1 as a list of UCI move strings (pv1_string already
    includes the first move, so this needn't prepend best_move_uci separately)."""
    if result.pv1_string:
        return result.pv1_string.split()
    if result.best_move_uci:
        return [result.best_move_uci]
    return []


def _format_pv(move_number_start: int, is_white_start: bool, sans: List[str]) -> str:
    """Numbered movetext starting mid-game, e.g. "14...Nxd5 15.Qe2 Nf4" -- unlike
    ai_chat._format_movetext, which always starts at move 1."""
    parts = []
    move_number = move_number_start
    is_white = is_white_start
    for san in sans:
        parts.append(f"{move_number}.{san}" if is_white else f"{move_number}...{san}")
        if not is_white:
            move_number += 1
        is_white = not is_white
    return " ".join(parts)


def _cache_key(game_id: int, ply: int) -> Tuple[Optional[float], int, int]:
    try:
        mtime = D.GAMES_PGN.stat().st_mtime if D.GAMES_PGN.exists() else None
    except OSError:
        mtime = None
    return (mtime, game_id, ply)


def _build_system_prompt(game_id: int, game: Any, moves: Optional[List[Any]], ply: int,
                         cache_key: Tuple[Optional[float], int, int]) -> Tuple[Optional[str], Optional[str]]:
    """(system_prompt, error) grounded in this ply's engine PVs -- shared by
    explain_move (the initial writeup) and explain_chat (follow-up questions about
    it), so a follow-up doesn't have to re-run Stockfish for a ply already explained."""
    cached = _prompt_cache.get(cache_key)
    if cached is not None:
        return cached, None

    move_number = (ply + 1) // 2
    is_white_move = ply % 2 == 1
    if ply < 1 or not moves or move_number > len(moves):
        return None, "No analyzed move at that position."

    row = moves[move_number - 1]
    san = row.white_move if is_white_move else row.black_move
    if not san:
        return None, "No analyzed move at that position."

    move_info = next(
        (mi for mi in extract_moves(game) if mi.move_number == move_number and mi.is_white_move == is_white_move),
        None,
    )
    if move_info is None:
        return None, "No analyzed move at that position."

    assess = row.assess_white if is_white_move else row.assess_black
    is_best = assess in _BEST_ASSESSMENTS

    try:
        with _engine_lock:
            engine = _get_engine()
            before_result = engine.analyze(
                move_info.fen_before, depth=_DEPTH, movetime=_MOVETIME,
                timeout_s=_TIMEOUT_S, pv_limit=_PV_LIMIT,
            )
            after_result = None
            if not is_best:
                after_result = engine.analyze(
                    move_info.fen_after, depth=_DEPTH, movetime=_MOVETIME,
                    timeout_s=_TIMEOUT_S, pv_limit=_PV_LIMIT,
                )
    except (RuntimeError, TimeoutError) as e:
        return None, f"Explanation isn't available: engine error ({e})."

    best_pv_uci = _pv_uci_list(before_result)
    best_sans = _pv_to_san(move_info.fen_before, best_pv_uci, _PV_LIMIT)
    best_pv_text = _format_pv(move_number, is_white_move, best_sans)

    after_pv_text = None
    if after_result is not None:
        after_move_number = move_number + (1 if not is_white_move else 0)
        after_is_white = not is_white_move
        after_pv_uci = _pv_uci_list(after_result)
        after_sans = _pv_to_san(move_info.fen_after, after_pv_uci, _PV_LIMIT)
        after_pv_text = _format_pv(after_move_number, after_is_white, after_sans)

    if not best_pv_text:
        return None, "The engine could not find a line to explain here."

    system_prompt = ai_chat.build_explain_prompt(game, moves, ply, best_pv_text, after_pv_text)
    _prompt_cache[cache_key] = system_prompt
    return system_prompt, None


def explain_move(game_id: int, game: Any, moves: Optional[List[Any]], ply: int,
                 game_result: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """(explanation, error) for the move at `ply` (>= 1) of `game`. Exactly one is
    not None. moves must be the game's already-analyzed MoveData rows (the caller
    is expected to have checked that already)."""
    cache_key = _cache_key(game_id, ply)
    cached = _explanation_cache.get(cache_key)
    if cached is not None:
        return cached, None

    system_prompt, error = _build_system_prompt(game_id, game, moves, ply, cache_key)
    if error:
        return None, error

    reply, error = ai_chat.chat(system_prompt, None, "Explain this move.")
    if error:
        return None, error

    _explanation_cache[cache_key] = reply
    return reply, None


def explain_chat(game_id: int, game: Any, moves: Optional[List[Any]], ply: int,
                 game_result: Optional[str], history: Optional[List[Dict[str, str]]],
                 message: str) -> Tuple[Optional[str], Optional[str]]:
    """(reply, error) for a follow-up question about the move-explanation at `ply`.
    Reuses the same engine-grounded system prompt `explain_move` built for the
    initial writeup (recomputing it via Stockfish if the user never actually clicked
    "Explain this move" for this ply, e.g. after a server restart cleared the cache)."""
    cache_key = _cache_key(game_id, ply)
    system_prompt, error = _build_system_prompt(game_id, game, moves, ply, cache_key)
    if error:
        return None, error
    return ai_chat.chat(system_prompt, history, message)
