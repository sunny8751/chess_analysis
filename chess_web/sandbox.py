"""Backend for the game page's "Try moves" sandbox: render an arbitrary FEN
as a board image, and grade a hypothetical move the same way CARA grades
real game moves (Best/Good/Inaccuracy/Mistake/Blunder/Miss).

No game/ply/DB awareness at all -- the client already has every mainline
FEN (`positions[i].fen` in game_detail.html), so a hypothetical line is just
FENs bouncing between the browser (chess.js, for legality/SAN) and here.
Kept as two separate calls rather than one combined endpoint: `render_position`
is pure `python-chess`, so it comes back in a few milliseconds and the board
can update the instant a move is made, while `assess_move` drives live
Stockfish twice (same engine singleton `chess_web.explain` uses, see
`chess_web.engine_pool`) and can take a second or two -- the caller fetches
it asynchronously so a slow engine doesn't stall the board update.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import chess

from chess_core import cara

cara.ensure_cara_on_path()

from app.services.move_analysis_service import MoveAnalysisService  # noqa: E402

from chess_web import board as B
from chess_web import engine_pool

_DEPTH = 15
_MOVETIME = 600
_TIMEOUT_S = 15.0


def render_position(fen: str, from_uci: Optional[str] = None, to_uci: Optional[str] = None,
                    size: int = 400) -> str:
    """SVG data-URI for `fen`, with the from/to squares highlighted as the
    last move when given (both or neither -- a partial pair is ignored)."""
    board = chess.Board(fen)
    lastmove = None
    if from_uci and to_uci:
        lastmove = chess.Move(chess.parse_square(from_uci), chess.parse_square(to_uci))
    return B.svg_data_uri(board, lastmove, size)


_THRESHOLDS = {'good_move_max_cpl': 50, 'inaccuracy_max_cpl': 100, 'mistake_max_cpl': 200}


def assess_move(fen: str, from_uci: str, to_uci: str, promotion: Optional[str] = None) -> Dict[str, Any]:
    """Grade a hypothetical move the same way `chess_core.analyze` grades real
    game moves: analyze the position before (for the engine's best alternative)
    and after (for the resulting eval), then run both through CARA's own
    `MoveAnalysisService.calculate_cpl` / `assess_move_quality` -- the exact
    logic `chess_core/analyze.py` uses for the real per-game analysis, just
    driven by a single ad-hoc move instead of a whole game.

    Book-move detection is intentionally skipped: it needs `OpeningService`
    config plumbing this sandbox has no reason to carry, and a book move
    played here just shows up as "Best Move" / "Good Move" instead, which is
    a fine simplification for a one-off hypothetical.
    """
    board_before = chess.Board(fen)
    is_white_move = board_before.turn == chess.WHITE

    move = chess.Move.from_uci(from_uci + to_uci + (promotion or ''))
    if move not in board_before.legal_moves:
        raise ValueError(f'Illegal move: {move.uci()}')
    move_san = board_before.san(move)
    board_after = board_before.copy(stack=False)
    board_after.push(move)

    with engine_pool._engine_lock:
        engine = engine_pool.get_engine()
        before_result = engine.analyze(fen, depth=_DEPTH, movetime=_MOVETIME, timeout_s=_TIMEOUT_S, pv_limit=1)
        after_result = engine.analyze(board_after.fen(), depth=_DEPTH, movetime=_MOVETIME, timeout_s=_TIMEOUT_S, pv_limit=1)

    played_normalized = MoveAnalysisService.normalize_move(move_san)
    best_normalized = (MoveAnalysisService.normalize_move(before_result.best_move_san)
                       if before_result.best_move_san else '')
    moves_match = bool(best_normalized and played_normalized == best_normalized)

    cpl = MoveAnalysisService.calculate_cpl(
        eval_before=before_result.eval_cp,
        eval_after=after_result.eval_cp,
        eval_after_best_move=before_result.eval_cp,
        is_white_move=is_white_move,
        is_mate=after_result.is_mate,
        is_mate_before=before_result.is_mate,
        is_mate_after_best=before_result.is_mate,
        mate_moves=after_result.mate_moves,
        mate_moves_before=before_result.mate_moves,
        mate_moves_after_best=before_result.mate_moves,
        moves_match=moves_match,
    )

    thresholds = dict(_THRESHOLDS, best_move_is_mate=before_result.is_mate)
    move_info = {'board_before': board_before, 'board_after': board_after, 'move': move, 'move_san': move_san}
    assessment = MoveAnalysisService.assess_move_quality(
        cpl, before_result.eval_cp, after_result.eval_cp, move_info,
        before_result.best_move_san or '', moves_match, thresholds,
    )

    eval_str = MoveAnalysisService.format_evaluation(
        after_result.eval_cp, after_result.is_mate, after_result.mate_moves, is_white_move)

    return {
        'assessment': assessment,
        'eval_str': eval_str,
        'best_san': before_result.best_move_san or None,
    }
