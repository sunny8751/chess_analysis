"""Qt-free ports of the CARA model classes chess_core/chess_web actually use.

vendor/CARA's app/models/{moveslist_model,database_model,move_classification_model}.py
each mix a plain data class (MoveData, GameData) or a settings holder
(MoveClassificationModel) into the same file as a QAbstractTableModel/QObject
subclass, so importing the file at all -- even just for the plain class --
pulls in PyQt6. That's a real problem on the deploy VM: PyQt6 has no aarch64
Linux wheel on PyPI, so it can't be installed there at all.

These are faithful ports of just the pieces CARA's service layer (which
chess_core does need: GameSummaryService, AnalysisDataStorageService, etc.)
actually touches -- same fields, same defaults, same behavior, minus the Qt
base class. `cara.py` registers these in `sys.modules` under the original
`app.models.*` names before anything else can import the real files, so
every `from app.models.moveslist_model import MoveData` (ours and CARA's own
service modules) transparently gets these instead.

Keep in sync with vendor/CARA if it's ever bumped and changes these classes'
fields.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


class MoveData:
    """Represents a single move's data. Port of moveslist_model.MoveData."""

    def __init__(self,
                 move_number: int,
                 white_move: str = "",
                 black_move: str = "",
                 eval_white: str = "",
                 eval_black: str = "",
                 cpl_white: str = "",
                 cpl_black: str = "",
                 cpl_white_2: str = "",
                 cpl_white_3: str = "",
                 cpl_black_2: str = "",
                 cpl_black_3: str = "",
                 assess_white: str = "",
                 assess_black: str = "",
                 best_white: str = "",
                 best_black: str = "",
                 best_white_2: str = "",
                 best_white_3: str = "",
                 best_black_2: str = "",
                 best_black_3: str = "",
                 white_is_top3: bool = False,
                 black_is_top3: bool = False,
                 white_depth: int = 0,
                 black_depth: int = 0,
                 white_seldepth: int = 0,
                 black_seldepth: int = 0,
                 eco: str = "",
                 opening_name: str = "",
                 comment: str = "",
                 white_capture: str = "",
                 black_capture: str = "",
                 white_material: int = 0,
                 black_material: int = 0,
                 white_queens: int = 0,
                 white_rooks: int = 0,
                 white_bishops: int = 0,
                 white_knights: int = 0,
                 white_pawns: int = 0,
                 black_queens: int = 0,
                 black_rooks: int = 0,
                 black_bishops: int = 0,
                 black_knights: int = 0,
                 black_pawns: int = 0,
                 fen_white: str = "",
                 fen_black: str = "") -> None:
        self.move_number = move_number
        self.white_move = white_move
        self.black_move = black_move
        self.eval_white = eval_white
        self.eval_black = eval_black
        self.cpl_white = cpl_white
        self.cpl_black = cpl_black
        self.cpl_white_2 = cpl_white_2
        self.cpl_white_3 = cpl_white_3
        self.cpl_black_2 = cpl_black_2
        self.cpl_black_3 = cpl_black_3
        self.assess_white = assess_white
        self.assess_black = assess_black
        self.best_white = best_white
        self.best_black = best_black
        self.best_white_2 = best_white_2
        self.best_white_3 = best_white_3
        self.best_black_2 = best_black_2
        self.best_black_3 = best_black_3
        self.white_is_top3 = white_is_top3
        self.black_is_top3 = black_is_top3
        self.white_depth = white_depth
        self.black_depth = black_depth
        self.white_seldepth = white_seldepth
        self.black_seldepth = black_seldepth
        self.eco = eco
        self.opening_name = opening_name
        self.comment = comment
        self.white_capture = white_capture
        self.black_capture = black_capture
        self.white_material = white_material
        self.black_material = black_material
        self.white_queens = white_queens
        self.white_rooks = white_rooks
        self.white_bishops = white_bishops
        self.white_knights = white_knights
        self.white_pawns = white_pawns
        self.black_queens = black_queens
        self.black_rooks = black_rooks
        self.black_bishops = black_bishops
        self.black_knights = black_knights
        self.black_pawns = black_pawns
        self.fen_white = fen_white
        self.fen_black = fen_black


class GameData:
    """Represents a single game's data. Port of database_model.GameData."""

    def __init__(self,
                 game_number: int,
                 white: str = "",
                 black: str = "",
                 result: str = "",
                 date: str = "",
                 moves: int = 0,
                 eco: str = "",
                 pgn: str = "",
                 event: str = "",
                 site: str = "",
                 white_elo: str = "",
                 black_elo: str = "",
                 time_control: str = "",
                 game_tags_raw: str = "",
                 game_tags: str = "",
                 analyzed: bool = False,
                 annotated: bool = False,
                 has_notes: bool = False,
                 notes: Optional[str] = None,
                 source_database: str = "",
                 file_position: int = 0,
                 ref_ply: int = 0) -> None:
        self.game_number = game_number
        self.white = white
        self.black = black
        self.result = result
        self.date = date
        self.moves = moves
        self.eco = eco
        self._pgn: str = pgn
        self.event = event
        self.site = site
        self.white_elo = white_elo
        self.black_elo = black_elo
        self.time_control = time_control
        self.game_tags_raw = game_tags_raw
        self.game_tags = game_tags
        self.analyzed = analyzed
        self.annotated = annotated
        self.has_notes = has_notes
        self.notes = notes
        self.source_database = source_database
        self.file_position = file_position
        self.ref_ply = ref_ply

    @property
    def pgn(self) -> str:
        return self._pgn

    @pgn.setter
    def pgn(self, value: str) -> None:
        self._pgn = value
        self._pgn_preview = None


class MoveClassificationModel:
    """Move classification settings. Qt-free port of
    move_classification_model.MoveClassificationModel (drops the QObject base
    and settings_changed signal -- nothing in chess_core/chess_web ever
    instantiates this with non-default settings or connects to that signal;
    GameSummaryService is always called with classification_model=None).
    """

    def __init__(self) -> None:
        self._good_move_max_cpl: int = 50
        self._inaccuracy_max_cpl: int = 100
        self._mistake_max_cpl: int = 200

        self._shallow_depth_min: int = 3
        self._shallow_depth_max: int = 7
        self._min_depths_show_error: int = 3
        self._shallow_error_classifications: List[str] = ["Mistake", "Blunder", "Miss"]
        self._candidate_selection: str = "best_move_only"
        self._exclude_already_winning_enabled: bool = True
        self._exclude_already_winning_threshold_cpl: int = 600

    @property
    def good_move_max_cpl(self) -> int:
        return self._good_move_max_cpl

    @property
    def inaccuracy_max_cpl(self) -> int:
        return self._inaccuracy_max_cpl

    @property
    def mistake_max_cpl(self) -> int:
        return self._mistake_max_cpl

    @property
    def shallow_depth_min(self) -> int:
        return self._shallow_depth_min

    @property
    def shallow_depth_max(self) -> int:
        return self._shallow_depth_max

    @property
    def min_depths_show_error(self) -> int:
        return self._min_depths_show_error

    @property
    def shallow_error_classifications(self) -> List[str]:
        return self._shallow_error_classifications

    @property
    def candidate_selection(self) -> str:
        return self._candidate_selection

    @property
    def exclude_already_winning_enabled(self) -> bool:
        return bool(self._exclude_already_winning_enabled)

    @property
    def exclude_already_winning_threshold_cpl(self) -> int:
        try:
            return int(self._exclude_already_winning_threshold_cpl)
        except Exception:
            return 600

    def load_settings(self, assessment_thresholds: Dict[str, int],
                       brilliant_criteria: Dict[str, Any]) -> None:
        self._good_move_max_cpl = assessment_thresholds.get("good_move_max_cpl", 50)
        self._inaccuracy_max_cpl = assessment_thresholds.get("inaccuracy_max_cpl", 100)
        self._mistake_max_cpl = assessment_thresholds.get("mistake_max_cpl", 200)

        self._shallow_depth_min = brilliant_criteria.get("shallow_depth_min", 2)
        self._shallow_depth_max = brilliant_criteria.get("shallow_depth_max", 6)
        self._min_depths_show_error = brilliant_criteria.get("min_depths_show_error", 1)
        self._shallow_error_classifications = list(
            brilliant_criteria.get("shallow_error_classifications", ["Mistake", "Blunder", "Miss"])
        )
        self._candidate_selection = brilliant_criteria.get("candidate_selection", "best_move_only")
        self._exclude_already_winning_enabled = bool(
            brilliant_criteria.get("exclude_already_winning_enabled", True)
        )
        self._exclude_already_winning_threshold_cpl = int(
            brilliant_criteria.get("exclude_already_winning_threshold_cpl", 600)
        )

    def update_assessment_thresholds(self, thresholds: Dict[str, int]) -> None:
        if "good_move_max_cpl" in thresholds:
            self._good_move_max_cpl = thresholds["good_move_max_cpl"]
        if "inaccuracy_max_cpl" in thresholds:
            self._inaccuracy_max_cpl = thresholds["inaccuracy_max_cpl"]
        if "mistake_max_cpl" in thresholds:
            self._mistake_max_cpl = thresholds["mistake_max_cpl"]

    def update_brilliant_criteria(self, criteria: Dict[str, Any]) -> None:
        if "shallow_depth_min" in criteria:
            self._shallow_depth_min = criteria["shallow_depth_min"]
        if "shallow_depth_max" in criteria:
            self._shallow_depth_max = criteria["shallow_depth_max"]
        if "min_depths_show_error" in criteria:
            self._min_depths_show_error = criteria["min_depths_show_error"]
        if "shallow_error_classifications" in criteria:
            self._shallow_error_classifications = list(criteria["shallow_error_classifications"])
        if "candidate_selection" in criteria:
            self._candidate_selection = criteria["candidate_selection"]
        if "exclude_already_winning_enabled" in criteria:
            self._exclude_already_winning_enabled = bool(criteria["exclude_already_winning_enabled"])
        if "exclude_already_winning_threshold_cpl" in criteria:
            try:
                self._exclude_already_winning_threshold_cpl = int(criteria["exclude_already_winning_threshold_cpl"])
            except Exception:
                pass

    def get_assessment_thresholds(self) -> Dict[str, int]:
        return {
            "good_move_max_cpl": self._good_move_max_cpl,
            "inaccuracy_max_cpl": self._inaccuracy_max_cpl,
            "mistake_max_cpl": self._mistake_max_cpl,
        }

    def get_brilliant_criteria(self) -> Dict[str, Any]:
        return {
            "shallow_depth_min": self._shallow_depth_min,
            "shallow_depth_max": self._shallow_depth_max,
            "min_depths_show_error": self._min_depths_show_error,
            "shallow_error_classifications": self._shallow_error_classifications,
            "candidate_selection": self._candidate_selection,
            "exclude_already_winning_enabled": bool(self._exclude_already_winning_enabled),
            "exclude_already_winning_threshold_cpl": int(self._exclude_already_winning_threshold_cpl),
        }
