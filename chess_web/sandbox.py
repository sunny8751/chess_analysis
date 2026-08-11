"""Backend for the game page's "Try moves" sandbox: render an arbitrary FEN
as a board image, suggest the engine's best move for it, and grade a
hypothetical move the same way CARA grades real game moves
(Best/Good/Inaccuracy/Mistake/Blunder/Miss).

No game/ply/DB awareness at all -- the client already has every mainline
FEN (`positions[i].fen` in game_detail.html), so a hypothetical line is just
FENs bouncing between the browser (chess.js, for legality/SAN) and here.
Kept as separate calls rather than one combined endpoint: `render_position`
is pure `python-chess`, so it comes back in a few milliseconds and the board
can update the instant a move is made, while `suggest_move`/`assess_move`
drive live Stockfish (same engine singleton `chess_web.explain` uses, see
`chess_web.engine_pool`) and can take a second or two -- the caller fetches
them asynchronously so a slow engine doesn't stall the board update.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import chess
import chess.svg

from chess_core import cara

cara.ensure_cara_on_path()

from app.services.move_analysis_service import MoveAnalysisService  # noqa: E402

from chess_web import board as B
from chess_web import engine_pool

_DEPTH = 15
_MOVETIME = 600
_TIMEOUT_S = 15.0


def render_position(fen: str, from_uci: Optional[str] = None, to_uci: Optional[str] = None,
                    size: int = 400, arrow_from: Optional[str] = None, arrow_to: Optional[str] = None,
                    orientation: bool = chess.WHITE) -> str:
    """SVG data-URI for `fen`, with the from/to squares highlighted as the
    last move when given (both or neither -- a partial pair is ignored), and
    a green arrow baked in from arrow_from to arrow_to when given -- same
    mechanism and color board.py's render_ply_positions uses to mark the
    engine's alternative on a real game move that wasn't its top choice, so
    a sandbox move gets the identical treatment once it's been graded."""
    board = chess.Board(fen)
    lastmove = None
    if from_uci and to_uci:
        lastmove = chess.Move(chess.parse_square(from_uci), chess.parse_square(to_uci))
    arrows = []
    if arrow_from and arrow_to:
        arrows = [chess.svg.Arrow(chess.parse_square(arrow_from), chess.parse_square(arrow_to), color="green")]
    return B.svg_data_uri(board, lastmove, size, arrows=arrows, orientation=orientation)


def _best_move_squares(result) -> tuple:
    """(from, to) square names for an AnalysisResult's top move, or (None, None)
    if there isn't one (position is already over, or the engine found nothing)."""
    if not result.best_move_uci or result.best_move_uci in ('(none)', '0000'):
        return None, None
    try:
        move = chess.Move.from_uci(result.best_move_uci)
        return chess.square_name(move.from_square), chess.square_name(move.to_square)
    except ValueError:
        return None, None


def suggest_move(fen: str) -> Dict[str, Any]:
    """Engine's top choice for the side to move in `fen`, or an all-None dict
    if the position is already over -- the "what should I play here" hint
    arrow shown while it's a side's turn, as opposed to `assess_move`'s
    after-the-fact grade of a move already made."""
    board = chess.Board(fen)
    if board.is_game_over():
        return {'best_san': None, 'best_from': None, 'best_to': None}
    with engine_pool._engine_lock:
        engine = engine_pool.get_engine()
        result = engine.analyze(fen, depth=_DEPTH, movetime=_MOVETIME, timeout_s=_TIMEOUT_S, pv_limit=1)
    best_from, best_to = _best_move_squares(result)
    return {'best_san': result.best_move_san or None, 'best_from': best_from, 'best_to': best_to}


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

    # The hint arrow for whoever moves next comes free out of after_result --
    # it's already an analysis of the resulting position, so no extra engine
    # call is needed to seed the next "what should I play here" suggestion.
    next_best_from = next_best_to = None
    if not board_after.is_game_over():
        next_best_from, next_best_to = _best_move_squares(after_result)

    return {
        'assessment': assessment,
        'eval_str': eval_str,
        'best_san': before_result.best_move_san or None,
        'next_best_san': after_result.best_move_san or None,
        'next_best_from': next_best_from,
        'next_best_to': next_best_to,
    }
