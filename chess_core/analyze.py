"""Full-game analysis, built to be faithful to CARA's real analysis pipeline.

Given a python-chess `chess.pgn.Game`, walks every move, drives Stockfish via
`chess_core.engine.Engine` (analyzing the position *before* each move for the
best alternative + PV2/PV3, and the position *after* each move for the
played move's evaluation -- exactly like CARA does), builds a list of CARA
`MoveData` rows the way `GameAnalysisController` does in
`vendor/CARA/app/controllers/game_analysis_controller.py`, and calls CARA's
real `GameSummaryService.calculate_summary()` on the result.

Faithfully reproduced from the controller:
- Engine call halving: the "position after move N" analysis is reused as
  "position before move N+1" (CARA's `_cached_best_move_info` /
  `_previous_evaluation` mechanism) -- see the `prev_after` variable below.
- CPL via `MoveAnalysisService.calculate_cpl()`, move-quality assessment via
  `MoveAnalysisService.assess_move_quality()`, PV2/PV3 CPL via
  `calculate_pv_cpl()`, material/piece-count tracking via
  `app.utils.material_tracker`, book-move detection via
  `BookMoveService` + `OpeningService` (ECO + bundled Polyglot books).

Intentionally NOT reproduced (out of scope for this first pass; see the
top-level report for why): post-game brilliancy refinement pass
(`brilliant_move_detection_*_service.py`) and the multi-ply
material-sacrifice lookahead used to upgrade a move to "Brilliant". Moves
that CARA would tag "Brilliant" will just show up here as "Best Move" /
"Good Move". Everything else in the per-move pipeline (CPL, classification,
book moves, material, FEN, PV2/PV3) matches CARA's controller.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import cara

cara.ensure_cara_on_path()

import chess  # noqa: E402
import chess.pgn  # noqa: E402

from app.models.moveslist_model import MoveData  # noqa: E402
from app.services.book_move_service import BookMoveService  # noqa: E402
from app.services.game_summary_service import GameSummary, GameSummaryService  # noqa: E402
from app.services.move_analysis_service import MoveAnalysisService  # noqa: E402
from app.services.opening_service import OpeningService  # noqa: E402
from app.utils.material_tracker import (  # noqa: E402
    calculate_material_count,
    count_pieces,
    get_captured_piece_letter,
)

from .engine import AnalysisResult, Engine  # noqa: E402

ProgressCallback = Callable[[int, int, bool, str, AnalysisResult], None]


@dataclass
class _MoveInfo:
    move_number: int
    is_white_move: bool
    move_san: str
    move: "chess.Move"
    fen_before: str
    fen_after: str
    board_before: "chess.Board"
    board_after: "chess.Board"


def extract_moves(game: "chess.pgn.Game") -> List[_MoveInfo]:
    """Mirror GameAnalysisController._extract_moves_for_analysis (mainline only)."""
    moves: List[_MoveInfo] = []
    board = game.board()
    move_number = 1
    node = game
    while node.variations:
        node = node.variation(0)
        move = node.move
        if move is None:
            break

        is_white_move = board.turn == chess.WHITE
        fen_before = board.fen()
        board_before = board.copy()

        board.push(move)
        fen_after = board.fen()
        board_after = board.copy()

        board.pop()
        move_san = board.san(move)
        board.push(move)

        moves.append(
            _MoveInfo(
                move_number=move_number,
                is_white_move=is_white_move,
                move_san=move_san,
                move=move,
                fen_before=fen_before,
                fen_after=fen_after,
                board_before=board_before,
                board_after=board_after,
            )
        )

        if not is_white_move:
            move_number += 1

    return moves


class GameAnalyzer:
    """Drives an `Engine` over an entire game and produces CARA MoveData + GameSummary."""

    def __init__(
        self,
        engine: Engine,
        config: Dict[str, Any],
        depth: int = 16,
        movetime: int = 0,
        use_opening_book: bool = True,
        analysis_timeout_s: float = 30.0,
    ) -> None:
        self.engine = engine
        self.config = config
        self.depth = depth
        self.movetime = movetime
        self.analysis_timeout_s = analysis_timeout_s

        thresholds = config.get("game_analysis", {}).get("assessment_thresholds", {})
        self.good_move_max_cpl = thresholds.get("good_move_max_cpl", 50)
        self.inaccuracy_max_cpl = thresholds.get("inaccuracy_max_cpl", 100)
        self.mistake_max_cpl = thresholds.get("mistake_max_cpl", 200)

        self.opening_service: Optional[OpeningService] = None
        self.book_move_service: Optional[BookMoveService] = None
        if use_opening_book:
            try:
                self.opening_service = OpeningService(config)
                self.opening_service.load()
                self.book_move_service = BookMoveService(config, self.opening_service)
            except Exception:
                # Degrade gracefully: book moves just won't be detected.
                self.opening_service = None
                self.book_move_service = None

    def _is_book_move(self, board_before: "chess.Board", move: "chess.Move") -> bool:
        if self.book_move_service is None:
            return False
        try:
            return self.book_move_service.is_book_move(board_before, move)
        except Exception:
            return False

    def _analyze_fen(self, fen: str) -> AnalysisResult:
        return self.engine.analyze(
            fen, depth=self.depth, movetime=self.movetime, timeout_s=self.analysis_timeout_s
        )

    def analyze_game(
        self,
        game: "chess.pgn.Game",
        game_result: Optional[str] = None,
        on_progress: Optional[ProgressCallback] = None,
    ) -> Tuple[List[MoveData], GameSummary]:
        move_infos = extract_moves(game)
        total_moves = move_infos[-1].move_number if move_infos else 0

        moves_data: List[MoveData] = [MoveData(move_number=i + 1) for i in range(total_moves)]
        for mi in move_infos:
            row = moves_data[mi.move_number - 1]
            if mi.is_white_move:
                row.white_move = mi.move_san
            else:
                row.black_move = mi.move_san

        prev_after: Optional[AnalysisResult] = None

        for mi in move_infos:
            before_result = prev_after if prev_after is not None else self._analyze_fen(mi.fen_before)

            is_book = self._is_book_move(mi.board_before, mi.move)

            eval_before = 0.0 if prev_after is None else prev_after.eval_cp
            is_mate_before = False if prev_after is None else prev_after.is_mate
            mate_moves_before = 0 if prev_after is None else prev_after.mate_moves

            eval_after_best_move = before_result.eval_cp
            is_mate_after_best = before_result.is_mate
            mate_moves_after_best = before_result.mate_moves

            after_result = self._analyze_fen(mi.fen_after)

            played_move_normalized = MoveAnalysisService.normalize_move(mi.move_san)
            best_move_normalized = (
                MoveAnalysisService.normalize_move(before_result.best_move_san)
                if before_result.best_move_san
                else ""
            )
            moves_match = bool(best_move_normalized and played_move_normalized == best_move_normalized)

            if is_book:
                cpl = 0.0
            else:
                cpl = MoveAnalysisService.calculate_cpl(
                    eval_before=eval_before,
                    eval_after=after_result.eval_cp,
                    eval_after_best_move=eval_after_best_move,
                    is_white_move=mi.is_white_move,
                    is_mate=after_result.is_mate,
                    is_mate_before=is_mate_before,
                    is_mate_after_best=is_mate_after_best,
                    mate_moves=after_result.mate_moves,
                    mate_moves_before=mate_moves_before,
                    mate_moves_after_best=mate_moves_after_best,
                    moves_match=moves_match,
                )

            if is_book:
                assess = "Book Move"
            else:
                thresholds = {
                    "good_move_max_cpl": self.good_move_max_cpl,
                    "inaccuracy_max_cpl": self.inaccuracy_max_cpl,
                    "mistake_max_cpl": self.mistake_max_cpl,
                    "best_move_is_mate": before_result.is_mate,
                }
                move_info_dict = {
                    "board_before": mi.board_before,
                    "board_after": mi.board_after,
                    "move": mi.move,
                    "move_san": mi.move_san,
                }
                assess = MoveAnalysisService.assess_move_quality(
                    cpl,
                    eval_before,
                    after_result.eval_cp,
                    move_info_dict,
                    before_result.best_move_san,
                    moves_match,
                    thresholds,
                    material_sacrifice=0,
                )

            pv2_score = before_result.pv2.score_cp if before_result.pv2.score_cp is not None else 0.0
            pv3_score = before_result.pv3.score_cp if before_result.pv3.score_cp is not None else 0.0
            cpl_2_str = ""
            cpl_3_str = ""
            if not is_book:
                if pv2_score != 0.0:
                    cpl_2 = MoveAnalysisService.calculate_pv_cpl(pv2_score, after_result.eval_cp, mi.is_white_move)
                    cpl_2_str = MoveAnalysisService.format_cpl(cpl_2)
                if pv3_score != 0.0:
                    cpl_3 = MoveAnalysisService.calculate_pv_cpl(pv3_score, after_result.eval_cp, mi.is_white_move)
                    cpl_3_str = MoveAnalysisService.format_cpl(cpl_3)

            eval_str = MoveAnalysisService.format_evaluation(
                after_result.eval_cp, after_result.is_mate, after_result.mate_moves, mi.is_white_move
            )
            cpl_str = MoveAnalysisService.format_cpl(cpl) if not is_book else ""

            row = moves_data[mi.move_number - 1]
            white_material_after = calculate_material_count(mi.board_after, is_white=True)
            black_material_after = calculate_material_count(mi.board_after, is_white=False)
            white_pieces = count_pieces(mi.board_after, is_white=True)
            black_pieces = count_pieces(mi.board_after, is_white=False)

            if mi.is_white_move:
                row.eval_white = eval_str
                row.cpl_white = cpl_str
                row.cpl_white_2 = cpl_2_str
                row.cpl_white_3 = cpl_3_str
                row.assess_white = assess
                if not is_book:
                    row.best_white = before_result.best_move_san
                    row.best_white_2 = before_result.pv2.move_san
                    row.best_white_3 = before_result.pv3.move_san
                    row.white_depth = before_result.depth
                    row.white_seldepth = before_result.seldepth
                    row.white_is_top3 = MoveAnalysisService.is_move_in_top3(
                        played_move_normalized,
                        before_result.best_move_san,
                        before_result.pv2.move_san,
                        before_result.pv3.move_san,
                    )
                row.white_capture = get_captured_piece_letter(mi.board_before, mi.move)
                row.white_material = white_material_after
                row.black_material = black_material_after
                row.white_queens = white_pieces[chess.QUEEN]
                row.white_rooks = white_pieces[chess.ROOK]
                row.white_bishops = white_pieces[chess.BISHOP]
                row.white_knights = white_pieces[chess.KNIGHT]
                row.white_pawns = white_pieces[chess.PAWN]
                row.black_queens = black_pieces[chess.QUEEN]
                row.black_rooks = black_pieces[chess.ROOK]
                row.black_bishops = black_pieces[chess.BISHOP]
                row.black_knights = black_pieces[chess.KNIGHT]
                row.black_pawns = black_pieces[chess.PAWN]
                row.fen_white = mi.board_after.fen()
            else:
                row.eval_black = eval_str
                row.cpl_black = cpl_str
                row.cpl_black_2 = cpl_2_str
                row.cpl_black_3 = cpl_3_str
                row.assess_black = assess
                if not is_book:
                    row.best_black = before_result.best_move_san
                    row.best_black_2 = before_result.pv2.move_san
                    row.best_black_3 = before_result.pv3.move_san
                    row.black_depth = before_result.depth
                    row.black_seldepth = before_result.seldepth
                    row.black_is_top3 = MoveAnalysisService.is_move_in_top3(
                        played_move_normalized,
                        before_result.best_move_san,
                        before_result.pv2.move_san,
                        before_result.pv3.move_san,
                    )
                row.black_capture = get_captured_piece_letter(mi.board_before, mi.move)
                row.white_material = white_material_after
                row.black_material = black_material_after
                row.white_queens = white_pieces[chess.QUEEN]
                row.white_rooks = white_pieces[chess.ROOK]
                row.white_bishops = white_pieces[chess.BISHOP]
                row.white_knights = white_pieces[chess.KNIGHT]
                row.white_pawns = white_pieces[chess.PAWN]
                row.black_queens = black_pieces[chess.QUEEN]
                row.black_rooks = black_pieces[chess.ROOK]
                row.black_bishops = black_pieces[chess.BISHOP]
                row.black_knights = black_pieces[chess.KNIGHT]
                row.black_pawns = black_pieces[chess.PAWN]
                row.fen_black = mi.board_after.fen()

            if self.opening_service is not None:
                try:
                    eco, name = self.opening_service.get_opening_info(mi.board_after.fen())
                    if eco:
                        row.eco = eco
                    if name:
                        row.opening_name = name
                except Exception:
                    pass

            if on_progress is not None:
                on_progress(mi.move_number, total_moves, mi.is_white_move, mi.move_san, after_result)

            prev_after = after_result

        summary = GameSummaryService(self.config).calculate_summary(moves_data, total_moves, game_result)
        return moves_data, summary
