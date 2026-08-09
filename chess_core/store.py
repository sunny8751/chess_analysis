"""Thin wrapper around CARA's AnalysisDataStorageService: our "database" is a
flat PGN file (data/games.pgn) where each game carries its analysis baked
into three PGN header tags:

    [CARAAnalysisData "<gzip+base64 JSON of MoveData rows>"]
    [CARAAnalysisInfo "App Version: ..., Created: ..."]
    [CARAAnalysisChecksum "<sha256 of the JSON>"]

This is exactly CARA's own on-disk format (see
vendor/CARA/doc/pgn_database_management.md and
app/services/analysis_data_storage_service.py) -- any tool that can read a
CARAAnalysisData tag (including CARA itself) can read data/games.pgn
produced here, and vice versa.

Multiple games are simply concatenated PGN blocks separated by a blank
line, same as any multi-game PGN file / what CARA's own database file looks
like on disk.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import cara

cara.ensure_cara_on_path()

import chess.pgn  # noqa: E402

from app.models.database_model import GameData  # noqa: E402
from app.models.moveslist_model import MoveData  # noqa: E402
from app.services.analysis_data_storage_service import AnalysisDataStorageService  # noqa: E402
from app.services.pgn_service import PgnService  # noqa: E402


def annotate_pgn(pgn_text: str, moves: List[MoveData], config: Dict[str, Any]) -> str:
    """Bake analysis MoveData into a PGN string's CARAAnalysisData/Info/Checksum tags.

    Returns the new PGN text (does not touch disk). Raises ValueError if the
    PGN text couldn't be parsed or storage failed.
    """
    game_data = GameData(game_number=0, pgn=pgn_text)
    ok = AnalysisDataStorageService.store_analysis_data(game_data, moves, config=config)
    if not ok:
        raise ValueError("AnalysisDataStorageService.store_analysis_data() failed (invalid PGN?)")
    return game_data.pgn


def save_game(path: Path, pgn_text: str, moves: List[MoveData], config: Dict[str, Any]) -> str:
    """Annotate `pgn_text` with `moves` and append it to `path` (created if needed).

    Returns the annotated PGN text that was appended.
    """
    annotated = annotate_pgn(pgn_text, moves, config)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    existing = path.exists() and path.stat().st_size > 0
    with path.open("a", encoding="utf-8") as f:
        if existing:
            f.write("\n\n")
        f.write(annotated.strip())
        f.write("\n")

    return annotated


def load_games(path: Path) -> List[Tuple["chess.pgn.Game", Optional[List[MoveData]]]]:
    """Read every game from `path`, returning (game, moves_or_None) pairs.

    moves is None for games that have no (or corrupted) CARAAnalysisData tag.
    """
    path = Path(path)
    results: List[Tuple["chess.pgn.Game", Optional[List[MoveData]]]] = []
    if not path.exists():
        return results

    with path.open("r", encoding="utf-8") as f:
        while True:
            game = chess.pgn.read_game(f)
            if game is None:
                break
            pgn_text = PgnService.export_game_to_pgn(game)
            game_data = GameData(game_number=len(results) + 1, pgn=pgn_text)
            try:
                moves = AnalysisDataStorageService.load_analysis_data(game_data)
            except Exception:
                moves = None
            results.append((game, moves))

    return results


def has_analysis(path: Path, game: "chess.pgn.Game") -> bool:
    """Check whether a parsed game (as read back from a PGN file) already has analysis data."""
    pgn_text = PgnService.export_game_to_pgn(game)
    game_data = GameData(game_number=0, pgn=pgn_text)
    return AnalysisDataStorageService.has_analysis_data(game_data)
