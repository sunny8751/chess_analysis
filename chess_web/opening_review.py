"""On-demand "what am I doing wrong in this opening" coaching writeup, aggregated
across every analyzed game that reached a given (eco, opening_name) -- the /stats
"most-played openings" drill-down.

Unlike chess_web.explain, this needs no live engine call: it reuses the
classification/CPL/best-move data already recorded on each MoveData row by the
original per-game analysis, so it's just a text-aggregation + one Claude call.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from chess_web import ai_chat
from chess_web import data as D

_cache: dict = {}


def _format_mistake(m: Dict[str, Any]) -> str:
    label = f"{m['move_number']}.{m['san']}" if m['is_white'] else f"{m['move_number']}...{m['san']}"
    bits = [f"vs {m['opponent']} ({m['date'] or 'undated'}): {label} -- {m['assess']}"]
    if m['cpl']:
        bits.append(f"CPL {m['cpl']}")
    if m['best'] and m['best'] != m['san']:
        bits.append(f"engine preferred {m['best']}")
    return ", ".join(bits)


def _build_prompt(eco: str, name: str, mistakes: List[Dict[str, Any]], player_name: str) -> str:
    game_count = len({m["game_id"] for m in mistakes})
    lines = "\n".join(_format_mistake(m) for m in mistakes)
    return f"""You are a chess coach reviewing {player_name}'s games in the {name} ({eco}) opening.

Below is every inaccuracy, mistake, miss, or blunder {player_name} made during the opening \
phase across {game_count} analyzed game(s) that reached this opening:

{lines}

Identify any recurring pattern in these mistakes -- a recurring idea, square, piece, or plan \
{player_name} keeps misplaying in this opening -- and explain concretely what {player_name} \
should do differently next time and why. Ground every claim only in the moves listed above; \
do not invent lines, squares, or plans not shown here. If the sample is too small or too varied \
to support a clear pattern, say so plainly instead of overreaching.

Write in short plain paragraphs (3-6 sentences total), no numbered lists, no bullet points, no \
headings. Reference moves in plain algebraic form (e.g. 14.Nf3 or 14...Nf3), no special formatting."""


def review(eco: str, name: str, player_name: str = D.PLAYER_NAME) -> Tuple[Optional[str], Optional[str]]:
    """(writeup, error) for the given opening key. Exactly one is not None. A game
    with no recorded mistakes in this opening is reported as writeup text (there's
    nothing wrong with that), not as an error."""
    try:
        mtime = D.GAMES_PGN.stat().st_mtime if D.GAMES_PGN.exists() else None
    except OSError:
        mtime = None
    cache_key = (mtime, eco, name)
    cached = _cache.get(cache_key)
    if cached is not None:
        return cached, None

    mistakes = D.opening_mistakes(eco, name, player_name)
    if not mistakes:
        return ("No recorded inaccuracies, mistakes, misses, or blunders in the opening phase "
                "for this line yet -- nothing to flag."), None

    prompt = _build_prompt(eco, name, mistakes, player_name)
    reply, error = ai_chat.chat(prompt, None, "Review my play in this opening.")
    if error:
        return None, error

    _cache[cache_key] = reply
    return reply, None
