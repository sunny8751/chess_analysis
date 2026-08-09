"""AI chat: assemble CARA-style position context, call Claude via the official SDK.

Deliberately NOT reusing vendor/CARA/app/services/ai_service.py, which
hand-rolls raw `requests` calls against api.anthropic.com/api.openai.com to
support CARA's multi-provider desktop app. For new code here we use the
official `anthropic` Python SDK instead. CARA's app/controllers/ai_chat_controller.py
and doc/ai_chat_integration.md were used only as the reference for *what*
context to assemble (FEN, PGN-so-far, move-reference formatting rules,
optional per-move analysis data) -- not for the API-call mechanics.

`client = anthropic.Anthropic()` reads ANTHROPIC_API_KEY from the environment
automatically; nothing here hardcodes or otherwise sources a key.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

import anthropic
import chess
import chess.pgn

MODEL = "claude-opus-5"
MAX_TOKENS = 1024

FORMATTING_RULES = (
    "Formatting rules: write in short plain paragraphs (2-4 sentences), no numbered "
    "lists, no bullet points, no headings. When you reference a move that was actually "
    'played in the game, wrap it exactly as it appears in the move list, e.g. "14. Nf3" '
    "for White or \"14... Nf3\" for Black. When you suggest a move that was NOT played, "
    'just state it plainly, e.g. "14. Re4 would have been stronger" -- do not use the '
    "wrapped form for moves that were not actually played."
)

_client: Optional["anthropic.Anthropic"] = None


def _get_client() -> "anthropic.Anthropic":
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def _find_move_row(moves: Optional[List[Any]], move_number: int) -> Optional[Any]:
    for m in moves or []:
        if m.move_number == move_number:
            return m
    return None


def _played_move_sequence(moves: Optional[List[Any]]) -> List[str]:
    seq: List[str] = []
    for m in moves or []:
        if m.white_move:
            seq.append(f"{m.move_number}.{m.white_move}")
        if m.black_move:
            seq.append(f"{m.move_number}...{m.black_move}")
    return seq


def build_system_prompt(game: "chess.pgn.Game", moves: Optional[List[Any]],
                        summary: Optional[Any], ply: int) -> str:
    """Assemble a system prompt for the position at `ply` (0 = starting position; ply N
    is the position after the Nth halfmove of the mainline). Mirrors CARA's own AI-chat
    prompt assembly (FEN + PGN-so-far + formatting rules + optional analysis context for
    that position), adapted to plain MoveData/GameSummary objects instead of CARA's Qt
    model/controller layer.
    """
    board = game.board()
    sans: List[str] = []
    node = game
    for _ in range(max(0, ply)):
        if not node.variations:
            break
        node = node.variation(0)
        sans.append(board.san(node.move))
        board.push(node.move)

    fen = board.fen()
    side_to_move = "White" if board.turn == chess.WHITE else "Black"

    h = game.headers
    white, black, result = h.get("White", "White"), h.get("Black", "Black"), h.get("Result", "*")

    pgn_so_far = _format_movetext(sans)

    move_number = (ply + 1) // 2 if ply >= 1 else 0
    is_white_move = (ply % 2 == 1) if ply >= 1 else None

    context_lines: List[str] = []
    if ply >= 1:
        row = _find_move_row(moves, move_number)
        if row is not None:
            san = row.white_move if is_white_move else row.black_move
            assess = row.assess_white if is_white_move else row.assess_black
            ev = row.eval_white if is_white_move else row.eval_black
            cpl = row.cpl_white if is_white_move else row.cpl_black
            best = row.best_white if is_white_move else row.best_black
            label = f"{move_number}.{san}" if is_white_move else f"{move_number}...{san}"
            bits = [f"Last move played: {label}"]
            if ev:
                bits.append(f"evaluation after this move: {ev}")
            if assess:
                bits.append(f"classification: {assess}")
            if cpl and assess != "Book Move":
                bits.append(f"centipawn loss: {cpl}")
            if best and assess not in ("Best Move", "Book Move") and best != san:
                bits.append(f"the engine's preferred move instead was {best}")
            context_lines.append(". ".join(bits) + ".")

    if summary is not None:
        for hl in getattr(summary, "highlights", []) or []:
            start = hl.move_number
            end = hl.move_number_end or hl.move_number
            if start <= move_number <= end and (is_white_move is None or hl.is_white == is_white_move):
                context_lines.append(f"Notable: {hl.description}")

    analysis_section = ""
    if context_lines:
        analysis_section = "\n\nAnalysis context for the current position:\n" + "\n".join(context_lines)

    played = _played_move_sequence(moves)
    played_section = ""
    if played:
        played_section = (
            "\n\nOnly the following moves were actually played in this game. Use the "
            "wrapped [move reference] form described in the formatting rules only for "
            "these exact notations:\n" + ", ".join(played)
        )

    return f"""You are a chess analysis assistant embedded in a game-review tool. You are \
discussing a specific game between {white} and {black} (result: {result}).

Current position (FEN): {fen}
Side to move: {side_to_move}
Moves so far: {pgn_so_far or "(starting position)"}
{analysis_section}{played_section}

{FORMATTING_RULES}

Answer the user's question about this position or game. Base your analysis on the exact \
position given above -- do not assume pieces or moves not present in the FEN/PGN."""


def _format_movetext(sans: List[str]) -> str:
    parts = []
    for i, san in enumerate(sans):
        if i % 2 == 0:
            parts.append(f"{i // 2 + 1}.{san}")
        else:
            parts.append(san)
    return " ".join(parts)


def chat(system_prompt: str, history: Optional[List[Dict[str, str]]],
         message: str) -> Tuple[Optional[str], Optional[str]]:
    """Send one turn to Claude. Returns (reply, error) -- exactly one is not None.

    Every failure mode (missing key, auth failure, network/API error, unexpected
    exception) is turned into a plain string in `error` rather than propagated, so
    the /api/chat route can always return clean JSON instead of a stack trace.
    """
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None, "AI chat isn't configured — set ANTHROPIC_API_KEY."

    messages: List[Dict[str, str]] = list(history or [])
    messages.append({"role": "user", "content": message})

    try:
        client = _get_client()
        response = client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=system_prompt,
            messages=messages,
        )
    except anthropic.AuthenticationError:
        return None, "AI chat isn't configured — set ANTHROPIC_API_KEY."
    except anthropic.APIStatusError as e:
        return None, f"AI chat request failed ({e.status_code})."
    except anthropic.APIConnectionError:
        return None, "AI chat request failed: could not reach the Anthropic API."
    except Exception as e:  # noqa: BLE001 - last-resort: never leak a stack trace to the client
        return None, f"AI chat request failed: {e}"

    if getattr(response, "stop_reason", None) == "refusal":
        return "The assistant declined to respond to this request.", None

    text_parts = [block.text for block in response.content if getattr(block, "type", None) == "text"]
    reply = "\n".join(text_parts).strip() or "(empty response)"
    return reply, None
