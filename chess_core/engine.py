"""Plain synchronous Stockfish (UCI engine) driver.

Drives CARA's UCICommunicationService directly -- no QThread, no
pyqtSignal, no Qt event loop. UCICommunicationService itself starts a
background daemon thread that reads the engine's stdout and pushes decoded
lines into a queue (that's how it makes `read_line(timeout=...)` behave
predictably across platforms); on top of that, everything here is a plain
blocking Python method call: `start_search()` then poll `read_line()` in a
while-loop until `bestmove`, mirroring the parsing logic in CARA's
GameAnalysisEngineThread._parse_info_line / _analyze_position
(app/services/game_analysis_engine_service.py) but called directly and
returning a normal Python value instead of emitting a Qt signal.

Score convention (matches CARA): eval_cp is always from White's
perspective. UCI reports `score cp <n>` from the perspective of the side to
move, so it is negated when black is to move.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional, Union

from . import cara

cara.ensure_cara_on_path()

import chess  # noqa: E402  (python-chess; safe now that vendor/CARA is on sys.path)
from app.services.uci_communication_service import UCICommunicationService  # noqa: E402


@dataclass
class PvLine:
    """One PV (principal variation) line from a MultiPV search."""

    move_uci: Optional[str] = None
    move_san: str = ""
    pv_string: str = ""
    score_cp: Optional[float] = None  # White-perspective centipawns
    is_mate: bool = False
    mate_moves: int = 0


@dataclass
class AnalysisResult:
    """Result of analyzing one FEN position to `bestmove`."""

    fen: str
    is_white_to_move: bool
    eval_cp: float  # White-perspective centipawns (or mate-derived pseudo-cp, see format below)
    is_mate: bool
    mate_moves: int  # positive = white mates, negative = black mates, 0 = side-to-move is mated
    best_move_uci: Optional[str]
    best_move_san: str
    pv1_string: str
    pv2: PvLine
    pv3: PvLine
    depth: int
    seldepth: int
    nps: int


@dataclass
class _SearchState:
    depth: int = 0
    seldepth: int = 0
    nps: int = 0
    best_score: Optional[float] = None
    best_is_mate: bool = False
    best_mate_moves: int = 0
    best_pv: str = ""
    best_move_uci: Optional[str] = None
    multipv: Dict[int, PvLine] = field(default_factory=lambda: {1: PvLine(), 2: PvLine(), 3: PvLine()})


class Engine:
    """Synchronous wrapper around one Stockfish (or any UCI engine) process."""

    def __init__(
        self,
        engine_path: Union[Path, str],
        threads: Optional[int] = None,
        multipv: int = 3,
        identifier: str = "chess_core",
    ) -> None:
        self.engine_path = Path(engine_path)
        self.threads = threads
        self.multipv = max(1, multipv)
        self.identifier = identifier
        self._uci: Optional[UCICommunicationService] = None

    def start(self) -> None:
        """Spawn the engine process, complete UCI handshake, apply options."""
        if self._uci is not None:
            return
        uci = UCICommunicationService(self.engine_path, identifier=self.identifier)
        if not uci.spawn_process():
            raise RuntimeError(f"Failed to spawn engine process: {self.engine_path}")
        ok, _ = uci.initialize_uci(timeout=5.0)
        if not ok:
            uci.cleanup()
            raise RuntimeError("Engine did not respond with uciok")
        if self.threads is not None:
            uci.set_option("Threads", self.threads, wait_for_ready=False)
        if self.multipv > 1:
            uci.set_option("MultiPV", self.multipv, wait_for_ready=False)
        if not uci.confirm_ready():
            uci.cleanup()
            raise RuntimeError("Engine did not respond with readyok after setting options")
        self._uci = uci

    def close(self) -> None:
        """Send quit, wait briefly, kill if necessary. Safe to call multiple times."""
        if self._uci is not None:
            self._uci.cleanup()
            self._uci = None

    def __enter__(self) -> "Engine":
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def analyze(
        self,
        fen: str,
        depth: int = 0,
        movetime: int = 0,
        timeout_s: float = 30.0,
        pv_limit: int = 5,
    ) -> AnalysisResult:
        """Analyze one FEN synchronously; blocks until `bestmove` (or timeout).

        depth/movetime follow UCICommunicationService.start_search()
        conventions: 0 means "unconstrained" for that parameter; if both are
        0 the engine gets `go infinite` (do not call with both 0 here, or
        pass your own timeout).

        pv_limit caps how many half-moves of each PV are kept (default 5,
        matching the original hardcoded behavior); callers that want a longer
        line to explain a tactic can raise it.
        """
        if self._uci is None:
            self.start()
        assert self._uci is not None

        board = chess.Board(fen)
        is_white_to_move = board.turn == chess.WHITE

        if not self._uci.set_position(fen):
            raise RuntimeError(f"Failed to set position: {fen}")
        if not self._uci.start_search(depth=depth, movetime=movetime):
            raise RuntimeError("Failed to start search")

        state = _SearchState()
        final_bestmove_uci: Optional[str] = None
        deadline = time.monotonic() + timeout_s

        while True:
            if not self._uci.is_process_alive():
                raise RuntimeError("Engine process terminated unexpectedly during analysis")
            if time.monotonic() > deadline:
                raise TimeoutError(f"Engine analysis timed out after {timeout_s}s (fen={fen})")

            line = self._uci.read_line(timeout=0.05)
            if not line:
                continue

            if line.startswith("info"):
                self._apply_info_line(line, is_white_to_move, state, pv_limit)
            elif line.startswith("bestmove"):
                parts = line.split()
                final_bestmove_uci = parts[1] if len(parts) >= 2 else None
                break

        return self._build_result(fen, board, is_white_to_move, state, final_bestmove_uci)

    @staticmethod
    def _apply_info_line(line: str, is_white_to_move: bool, state: _SearchState, pv_limit: int = 5) -> None:
        """Update `state` from one `info ...` line. Mirrors
        GameAnalysisEngineThread._parse_info_line (game_analysis_engine_service.py)."""
        parts = line.split()

        multipv_num = 1
        if "multipv" in parts:
            idx = parts.index("multipv")
            if idx + 1 < len(parts):
                try:
                    multipv_num = int(parts[idx + 1])
                    if multipv_num < 1 or multipv_num > 3:
                        multipv_num = 1
                except ValueError:
                    multipv_num = 1

        if "depth" in parts:
            idx = parts.index("depth")
            if idx + 1 < len(parts):
                try:
                    d = int(parts[idx + 1])
                    state.depth = max(state.depth, d)
                except ValueError:
                    pass

        if "seldepth" in parts:
            idx = parts.index("seldepth")
            if idx + 1 < len(parts):
                try:
                    sd = int(parts[idx + 1])
                    state.seldepth = max(state.seldepth, sd)
                except ValueError:
                    pass

        if "nps" in parts:
            idx = parts.index("nps")
            if idx + 1 < len(parts):
                try:
                    state.nps = int(parts[idx + 1])
                except ValueError:
                    pass

        if "score" in parts:
            idx = parts.index("score")
            if idx + 1 < len(parts):
                score_type = parts[idx + 1]
                score_value: Optional[float] = None
                is_mate_score = False
                mate_moves_value = 0

                if score_type == "cp" and idx + 2 < len(parts):
                    try:
                        centipawns = int(parts[idx + 2])
                        if not is_white_to_move:
                            centipawns = -centipawns
                        score_value = float(centipawns)
                    except ValueError:
                        score_value = None
                elif score_type == "mate" and idx + 2 < len(parts):
                    try:
                        mate_moves_raw = int(parts[idx + 2])
                        if mate_moves_raw == 0:
                            if not is_white_to_move:
                                mate_moves_value = 0
                                score_value = 10000.0
                            else:
                                mate_moves_value = 0
                                score_value = -10000.0
                        else:
                            mate_moves_value = -mate_moves_raw if not is_white_to_move else mate_moves_raw
                            score_value = (
                                10000.0 - (mate_moves_value * 100)
                                if mate_moves_value > 0
                                else -10000.0 - (abs(mate_moves_value) * 100)
                            )
                        is_mate_score = True
                    except ValueError:
                        score_value = None

                if score_value is not None and "upperbound" not in parts and "lowerbound" not in parts:
                    pv = state.multipv[multipv_num]
                    pv.score_cp = score_value
                    pv.is_mate = is_mate_score
                    pv.mate_moves = mate_moves_value
                    if multipv_num == 1:
                        state.best_score = score_value
                        state.best_is_mate = is_mate_score
                        state.best_mate_moves = mate_moves_value

        if "pv" in parts:
            idx = parts.index("pv")
            if idx + 1 < len(parts):
                pv_moves = parts[idx + 1 :][:pv_limit]
                first_move_uci = pv_moves[0] if pv_moves else None
                pv = state.multipv[multipv_num]
                pv.move_uci = first_move_uci
                pv.pv_string = " ".join(pv_moves)
                if multipv_num == 1:
                    state.best_pv = pv.pv_string
                    state.best_move_uci = first_move_uci

    @staticmethod
    def _build_result(
        fen: str,
        board: "chess.Board",
        is_white_to_move: bool,
        state: _SearchState,
        final_bestmove_uci: Optional[str],
    ) -> AnalysisResult:
        pv1 = state.multipv[1]
        pv1_move_uci = pv1.move_uci or final_bestmove_uci or state.best_move_uci

        best_move_san = ""
        if pv1_move_uci and pv1_move_uci not in ("(none)", "0000"):
            try:
                move = chess.Move.from_uci(pv1_move_uci)
                if move in board.legal_moves:
                    best_move_san = board.san(move)
                else:
                    best_move_san = pv1_move_uci
            except Exception:
                best_move_san = pv1_move_uci

        for pv in (state.multipv[2], state.multipv[3]):
            if pv.move_uci:
                try:
                    move = chess.Move.from_uci(pv.move_uci)
                    pv.move_san = board.san(move) if move in board.legal_moves else pv.move_uci
                except Exception:
                    pv.move_san = pv.move_uci

        if state.best_score is not None:
            final_score = state.best_score
            final_is_mate = state.best_is_mate
            final_mate_moves = state.best_mate_moves
        else:
            # No score at all -- typically a terminal/near-terminal position.
            is_null_ish = pv1_move_uci in (None, "(none)", "0000") or (
                pv1_move_uci and len(pv1_move_uci) >= 4 and pv1_move_uci[:2] == pv1_move_uci[2:4]
            )
            if is_null_ish:
                final_score, final_is_mate, final_mate_moves = 0.0, True, 0
            else:
                final_score, final_is_mate, final_mate_moves = 0.0, False, 0

        return AnalysisResult(
            fen=fen,
            is_white_to_move=is_white_to_move,
            eval_cp=final_score,
            is_mate=final_is_mate,
            mate_moves=final_mate_moves,
            best_move_uci=pv1_move_uci,
            best_move_san=best_move_san,
            pv1_string=pv1.pv_string or state.best_pv,
            pv2=state.multipv[2],
            pv3=state.multipv[3],
            depth=state.depth,
            seldepth=state.seldepth,
            nps=state.nps,
        )
