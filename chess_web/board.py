"""Server-side board rendering for the game-detail replay viewer.

No client-side chess engine or legal-move logic needed: for every ply we
render the position as an SVG with `chess.svg.board()` (shipped by
python-chess itself, no extra dependency) and hand the client a plain list of
pre-rendered images. The JS side is then just "show ply N's image, hide the
rest" plus prev/next buttons -- a replay viewer, not an interactive board.
"""

from __future__ import annotations

import base64
from typing import Any, Dict, List

import chess
import chess.pgn
import chess.svg


def render_ply_positions(game: "chess.pgn.Game", size: int = 400) -> List[Dict[str, Any]]:
    """One entry per ply along the mainline (ply 0 = starting position), each with a
    base64 SVG data-URI, the FEN, and the SAN of the move that produced it (None at ply 0).
    Mirrors `chess_core.analyze.extract_moves`'s mainline-only walk.
    """
    positions: List[Dict[str, Any]] = []
    board = game.board()

    positions.append({
        "ply": 0,
        "san": None,
        "move_number": 0,
        "is_white_move": None,
        "fen": board.fen(),
        "svg_data_uri": _svg_data_uri(board, None, size),
    })

    node = game
    ply = 0
    while node.variations:
        node = node.variation(0)
        move = node.move
        if move is None:
            break
        is_white_move = board.turn == chess.WHITE
        san = board.san(move)
        board.push(move)
        ply += 1
        positions.append({
            "ply": ply,
            "san": san,
            "move_number": (ply + 1) // 2,
            "is_white_move": is_white_move,
            "fen": board.fen(),
            "svg_data_uri": _svg_data_uri(board, move, size),
        })

    return positions


def _svg_data_uri(board: "chess.Board", lastmove, size: int) -> str:
    svg = chess.svg.board(board, lastmove=lastmove, size=size)
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"
