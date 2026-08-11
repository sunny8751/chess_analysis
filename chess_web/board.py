"""Server-side board rendering for the game-detail replay viewer.

No client-side chess engine or legal-move logic needed: for every ply we
render the position as an SVG with `chess.svg.board()` (shipped by
python-chess itself, no extra dependency) and hand the client a plain list of
pre-rendered images. The JS side is then just "show ply N's image, hide the
rest" plus prev/next buttons -- a replay viewer, not an interactive board.

Each ply also carries enough geometry for the client to animate a "flying
piece" between the previous and next position instead of just swapping
images: the moved piece's own SVG art (cut from the same PIECES defs
chess.svg draws the board with) plus percentage coordinates for its from/to
squares, and the rook's for castling moves. And when a move wasn't the
engine's top choice, its SVG gets a green arrow baked in showing what was.
"""

from __future__ import annotations

import base64
from typing import Any, Dict, List, Optional, Tuple

import chess
import chess.pgn
import chess.svg

# Matches chess.svg.board()'s internal layout for our fixed call shape
# (coordinates=True, borders=False): an 8x8 grid of 45-unit squares inset by
# a 15-unit coordinate margin, in a 390x390 viewBox. Used to place the
# move-quality icon and the animated piece in the *rendered* (percentage)
# image regardless of the `size` we actually render at, since the SVG
# viewBox scaling is uniform. If those chess.svg defaults ever change, this drifts.
_SQUARE = 45.0
_MARGIN = 15.0
_FULL = 2 * _MARGIN + 8 * _SQUARE


def _square_pct(square: int, fx: float, fy: float, orientation: bool = chess.WHITE) -> Tuple[float, float]:
    """(x%, y%) of a point `fx`,`fy` of the way across `square`'s cell (0,0 =
    top-left corner, 1,1 = bottom-right), in the *rendered* image -- i.e.
    already accounting for `orientation` flipping which corner of the SVG
    each square lands in, the same way chess.svg.board(orientation=...) does.
    fx/fy stay fixed regardless of orientation, so a badge asking for "near
    the top-right of the square" ends up in the same visual corner (not
    overlapping the piece glyph) whichever side the board is drawn from."""
    file_index = chess.square_file(square)
    rank_index = chess.square_rank(square)
    if orientation == chess.WHITE:
        h_index, v_index = file_index, 7 - rank_index
    else:
        h_index, v_index = 7 - file_index, rank_index
    x = _MARGIN + (h_index + fx) * _SQUARE
    y = _MARGIN + (v_index + fy) * _SQUARE
    return (100.0 * x / _FULL, 100.0 * y / _FULL)


def _square_center_pct(square: int, orientation: bool = chess.WHITE) -> Tuple[float, float]:
    return _square_pct(square, 0.5, 0.5, orientation)


def _square_corner_pct(square: int, orientation: bool = chess.WHITE) -> Tuple[float, float]:
    """Near the top-right of the square (not dead center), so the move-quality
    badge doesn't sit on top of the piece glyph chess.svg draws there."""
    return _square_pct(square, 0.80, 0.20, orientation)


def _piece_svg_data_uri(symbol: str) -> str:
    """Standalone image of a single board piece, cut from the same PIECES defs
    chess.svg.board() draws with, so the "flying" piece during move
    animations matches the static piece art exactly. No fixed pixel size --
    it's vector, so the client's CSS controls the displayed size."""
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_SQUARE:g} {_SQUARE:g}">'
        f"{chess.svg.PIECES[symbol]}</svg>"
    )
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def _castle_rook_squares(board: "chess.Board", move: "chess.Move") -> Optional[Tuple[int, int]]:
    """(from_square, to_square) of the rook a castling move also relocates,
    else None. Must be called on the pre-push board."""
    if not (board.is_kingside_castling(move) or board.is_queenside_castling(move)):
        return None
    rank = chess.square_rank(move.from_square)
    rook_file_from = 7 if board.is_kingside_castling(move) else 0
    rook_file_to = 5 if board.is_kingside_castling(move) else 3
    return chess.square(rook_file_from, rank), chess.square(rook_file_to, rank)


def _castle_rook_move(board: "chess.Board", move: "chess.Move",
                      orientation: bool = chess.WHITE) -> Optional[Dict[str, Any]]:
    """For a castling move, the rook's own from/to squares + piece art, so the
    client can animate it flying alongside the king. None for any other move."""
    squares = _castle_rook_squares(board, move)
    if squares is None:
        return None
    rook_from_square, rook_to_square = squares
    rook = board.piece_at(rook_from_square)
    from_x, from_y = _square_center_pct(rook_from_square, orientation)
    to_x, to_y = _square_center_pct(rook_to_square, orientation)
    return {
        "piece_svg": _piece_svg_data_uri(rook.symbol()),
        "from_x_pct": from_x, "from_y_pct": from_y,
        "to_x_pct": to_x, "to_y_pct": to_y,
    }


def _best_move_by_ply(moves) -> Dict[int, Tuple[str, str]]:
    """ply -> (best_san, assessment) for every half-move CARA analyzed, keyed
    the same way move_rows pairs MoveData to ply in app.py (ply 2n-1 = white's
    move n, ply 2n = black's)."""
    by_ply: Dict[int, Tuple[str, str]] = {}
    for m in moves or []:
        if m.white_move:
            by_ply[m.move_number * 2 - 1] = (m.best_white, m.assess_white)
        if m.black_move:
            by_ply[m.move_number * 2] = (m.best_black, m.assess_black)
    return by_ply


def render_ply_positions(game: "chess.pgn.Game", moves=None, size: int = 400,
                         orientation: bool = chess.WHITE) -> List[Dict[str, Any]]:
    """One entry per ply along the mainline (ply 0 = starting position), each with a
    base64 SVG data-URI, the FEN, and the SAN of the move that produced it (None at ply 0).
    Mirrors `chess_core.analyze.extract_moves`'s mainline-only walk.

    When `moves` (CARA's analyzed MoveData list) is given, a ply whose played
    move wasn't the engine's top choice also gets a green arrow baked into its
    SVG pointing from that piece's square to where the best move would have gone.

    `orientation` (chess.WHITE/chess.BLACK) flips the board so the tracked
    player's own pieces render at the bottom, same as every chess site does.
    """
    positions: List[Dict[str, Any]] = []
    board = game.board()
    best_by_ply = _best_move_by_ply(moves)

    positions.append({
        "ply": 0,
        "san": None,
        "move_number": 0,
        "is_white_move": None,
        "fen": board.fen(),
        "svg_data_uri": _svg_data_uri(board, None, size, orientation=orientation),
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

        piece = board.piece_at(move.from_square)
        anim_from_x, anim_from_y = _square_center_pct(move.from_square, orientation)
        anim_to_x, anim_to_y = _square_center_pct(move.to_square, orientation)
        icon_x, icon_y = _square_corner_pct(move.to_square, orientation)
        moved_piece_svg = _piece_svg_data_uri(piece.symbol())
        rook_squares = _castle_rook_squares(board, move)
        castle_rook = _castle_rook_move(board, move, orientation)

        best_san, assess = best_by_ply.get(ply + 1, (None, None))
        arrows = []
        if best_san and assess not in ("Best Move", "Book Move"):
            try:
                best_move = board.parse_san(best_san)
                arrows = [chess.svg.Arrow(best_move.from_square, best_move.to_square, color="green")]
            except ValueError:
                pass

        board.push(move)
        ply += 1

        # A board rendered like the post-move position but with the piece(s)
        # that are about to "fly" erased from their landing square, so the
        # client can show this in place of the static board image for the
        # animation's duration: otherwise the real post-move (or pre-move,
        # depending on direction) image keeps drawing that piece at rest for
        # the whole transition, and it looks duplicated next to the flying
        # copy sliding across it.
        transit_board = board.copy(stack=False)
        transit_board.remove_piece_at(move.to_square)
        if rook_squares:
            transit_board.remove_piece_at(rook_squares[1])

        positions.append({
            "ply": ply,
            "san": san,
            "move_number": (ply + 1) // 2,
            "is_white_move": is_white_move,
            "fen": board.fen(),
            "svg_data_uri": _svg_data_uri(board, move, size, arrows=arrows, orientation=orientation),
            "transit_svg_data_uri": _svg_data_uri(transit_board, move, size, orientation=orientation),
            "to_x_pct": icon_x,
            "to_y_pct": icon_y,
            "anim_from_x_pct": anim_from_x,
            "anim_from_y_pct": anim_from_y,
            "anim_to_x_pct": anim_to_x,
            "anim_to_y_pct": anim_to_y,
            "moved_piece_svg": moved_piece_svg,
            "castle_rook": castle_rook,
        })

    return positions


def _svg_data_uri(board: "chess.Board", lastmove, size: int, arrows=None,
                  orientation: bool = chess.WHITE) -> str:
    svg = chess.svg.board(board, lastmove=lastmove, size=size, arrows=arrows or [], orientation=orientation)
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"
