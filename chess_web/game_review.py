"""On-demand "walk me through my mistakes in this game" coaching writeup -- the
"Review My Errors" panel's per-game counterpart to chess_web.opening_review's
per-opening one.

Like opening_review, this needs no live engine call: it reuses the
classification/CPL/best-move data already recorded on each MoveData row (plus, when
present, the 2nd/3rd-ranked candidates) by the original per-game analysis. Unlike
opening_review's single free-form paragraph, this asks Claude for one short coaching
step per flagged move in one batched call, parsed back into a list positionally
matching chess_web.data.game_mistakes' output order -- so the panel can step through
mistakes with instant, already-fetched text instead of a per-step round trip.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from chess_web import ai_chat
from chess_web import data as D

_cache: dict = {}

_STEP_RE = re.compile(r"(?m)^STEP\s+(\d+):\s*")


def _format_mistake_block(index: int, m: Dict[str, Any]) -> str:
    label = f"{m['move_number']}.{m['san']}" if m['is_white'] else f"{m['move_number']}...{m['san']}"
    best = m['best'] or "(not recorded)"
    lines = [
        f"Mistake {index + 1} -- {label} ({m['assess']}" + (f", CPL {m['cpl']}" if m['cpl'] else "") + "):",
        f"  Position before this move (FEN): {m['fen_before']}",
        f"  You played: {m['san']}",
        f"  Engine's preferred move instead: {best}",
    ]
    others = [x for x in (m.get('best2'), m.get('best3')) if x and x not in (m['san'], best)]
    if others:
        lines.append(f"  Other reasonable options the engine considered: {', '.join(others)}")
    return "\n".join(lines)


def _build_prompt(game: Any, mistakes: List[Dict[str, Any]], player_name: str) -> str:
    h = game.headers
    white, black, result = h.get("White", "White"), h.get("Black", "Black"), h.get("Result", "*")
    n = len(mistakes)
    blocks = "\n\n".join(_format_mistake_block(i, m) for i, m in enumerate(mistakes))

    return f"""You are a chess coach reviewing {player_name}'s game between {white} and \
{black} (result: {result}).

Below are {n} moves {player_name} played in this game that were flagged as an inaccuracy, \
mistake, miss, or blunder, each with the exact position beforehand:

{blocks}

For each mistake above, write a short coaching step (2-3 sentences) explaining, concretely \
and grounded only in the FEN and moves given for that step, why the engine's suggested move \
was better than what {player_name} played -- name the actual idea (a hanging piece, a fork, \
a weak square, a missed pawn break, a better plan), not just a restatement of the \
classification or centipawn loss. Address {player_name} directly as "you". Do not invent \
pieces, squares, or lines not deducible from the FEN given for that step. If a step's engine \
move wasn't recorded, just explain concretely what was wrong with the move played.

Respond with exactly {n} blocks, one per mistake, in the same order as listed above. Each \
block must start on its own line with the exact text "STEP <n>:" (e.g. "STEP 1:", \
"STEP 2:", ...) immediately followed by that mistake's explanation. Output nothing else: no \
preamble, no summary, no headings, no bullet points."""


def _parse_steps(reply: str, n: int) -> Optional[List[str]]:
    parts = _STEP_RE.split(reply.strip())
    if len(parts) != 1 + 2 * n:
        return None
    steps = []
    for i in range(n):
        try:
            if int(parts[1 + 2 * i]) != i + 1:
                return None
        except ValueError:
            return None
        text = parts[2 + 2 * i].strip()
        if not text:
            return None
        steps.append(text)
    return steps


def review(game_id: int, game: Any, moves: Optional[List[Any]],
          player_name: str = D.PLAYER_NAME) -> Tuple[Optional[List[str]], Optional[str]]:
    """(steps, error) for game_id's flagged mistakes, one coaching step per mistake in
    game_mistakes' order. Exactly one is not None. A game with no recorded mistakes
    returns an empty list, not an error -- there's nothing wrong with that."""
    try:
        mtime = D.GAMES_PGN.stat().st_mtime if D.GAMES_PGN.exists() else None
    except OSError:
        mtime = None
    cache_key = (mtime, game_id)
    cached = _cache.get(cache_key)
    if cached is not None:
        return cached, None

    mistakes = D.game_mistakes(game_id, player_name)
    if not mistakes:
        return [], None

    prompt = _build_prompt(game, mistakes, player_name)
    max_tokens = min(8192, 400 + 200 * len(mistakes))
    reply, error = ai_chat.chat(prompt, None, "Review my mistakes in this game.", max_tokens=max_tokens)
    if error:
        return None, error

    steps = _parse_steps(reply, len(mistakes))
    if steps is None:
        return None, "Coaching notes couldn't be parsed from the AI response -- please try again."

    _cache[cache_key] = steps
    return steps, None
