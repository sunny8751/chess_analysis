"""Web front end for chess_analysis: game list, per-game report + replay
viewer + AI chat, and an aggregate player-stats page.

Standalone: run via scripts/serve.py (Flask dev server on :8766 by default).
Also mountable as a Blueprint inside another Flask app (WooBoard, the same
way golf_analysis's golf_bp is mounted there) -- `chess_bp` is registered
under a URL prefix in that case, and every internal `url_for` here is
blueprint-relative so it works either way.
"""

from __future__ import annotations

import datetime

from flask import Blueprint, abort, jsonify, render_template, request

from chess_web import ai_chat
from chess_web import board as B
from chess_web import charts as C
from chess_web import data as D
from chess_web import explain as E
from chess_web import game_review as GR
from chess_web import opening_review as OR
from chess_web import pending as P
from chess_web import sandbox as S

chess_bp = Blueprint('chess', __name__, template_folder='templates',
                     static_folder='static', static_url_path='/chess-static')

BOARD_SIZE = 400

# Move-classification -> (badge color class, glyph), reusing chess/base.html's
# status palette (good/warning/serious/critical) plus a dedicated "brilliant"
# color, mirroring the classic Informant annotation symbols (!!, !, ?!, ?, ??)
# the way chess.com's move icons do.
_ASSESS_ICON = {
    'Best Move': ('good', '★'),       # ★
    'Good Move': ('good', '✓'),       # ✓
    'Book Move': ('muted', '\U0001F4D6'),  # 📖
    'Inaccuracy': ('warning', '?!'),
    'Mistake': ('serious', '?'),
    'Miss': ('serious', '✗'),         # ✗
    'Blunder': ('critical', '??'),
}


def badge_for(assessment):
    if not assessment:
        return {'cls': 'muted', 'icon': ''}
    if assessment.startswith('Brilliant'):
        return {'cls': 'brilliant', 'icon': '!!'}
    cls, icon = _ASSESS_ICON.get(assessment, ('muted', ''))
    return {'cls': cls, 'icon': icon}


def fmt_pct(v):
    return '—' if v is None else f'{v:.1f}'


def fmt1(v):
    return '—' if v is None else f'{v:.1f}'


# PGN Date ("YYYY.MM.DD", chess.com/lichess convention) -> a short relative label,
# same idea as chess.com/lichess's own game lists. Falls back to the raw string for
# anything that doesn't fully parse (missing "??" components, empty, future-dated).
def relative_date(date_str):
    if not date_str:
        return '—'
    try:
        year, month, day = (int(p) for p in date_str.split('.'))
        date = datetime.date(year, month, day)
    except (ValueError, TypeError):
        return date_str
    days = (datetime.date.today() - date).days
    if days < 0:
        return date_str
    if days == 0:
        return 'Today'
    if days == 1:
        return 'Yesterday'
    if days < 7:
        return f'{days}d ago'
    if days < 30:
        return f'{days // 7}w ago'
    if days < 365:
        return f'{days // 30}mo ago'
    return f'{days // 365}y ago'


def rolling_average(values, window=10):
    """Trailing simple moving average, smoothing the /stats accuracy and average-CPL
    trend charts so a single spiky game doesn't dominate the line. Uses however many
    games are available at the start of the series rather than padding/truncating."""
    out = []
    for i in range(len(values)):
        chunk = values[max(0, i - window + 1):i + 1]
        out.append(sum(chunk) / len(chunk))
    return out


# PGN TimeControl values seen in data/games.pgn: "-" (no clock), "base+inc" in
# seconds (e.g. "600+5"), plain "base" with no increment, or "1/<seconds>" for
# correspondence (days per move) -- normalize all of those into the compact
# "minutes+increment" shorthand lichess/chess.com use.
def fmt_time_control(tc):
    if not tc or tc == '-':
        return 'Unlimited'
    if tc.startswith('1/'):
        try:
            days = int(tc[2:]) / 86400
        except ValueError:
            return tc
        return f'{days:g}d/move'
    base, _, inc = tc.partition('+')
    try:
        minutes = int(base) / 60
    except ValueError:
        return tc
    inc_s = int(inc) if inc else 0
    return f'{minutes:g}+{inc_s}' if inc_s else f'{minutes:g} min'


# Threshold -> status-color-class helpers so /stats can color numbers instead of
# leaving them as plain text, reusing the same good/warning/serious/critical tokens
# as the move-quality badges. Bands are rough personal-dataset heuristics, not a
# rating standard.
def accuracy_class(v):
    if v is None:
        return 'muted'
    if v >= 85:
        return 'good'
    if v >= 70:
        return 'warning'
    if v >= 55:
        return 'serious'
    return 'critical'


def cpl_class(v):
    if v is None:
        return 'muted'
    if v <= 15:
        return 'good'
    if v <= 30:
        return 'warning'
    if v <= 50:
        return 'serious'
    return 'critical'


def blunder_class(v):
    if v is None:
        return 'muted'
    if v <= 3:
        return 'good'
    if v <= 8:
        return 'warning'
    if v <= 15:
        return 'serious'
    return 'critical'


# D.termination_reason() label -> glyph, shown next to the result tag instead of the
# raw "(Time)"/"(Resignation)" text so the header line stays short -- the full label
# is still available as a title/aria-label tooltip. Keyed lowercase so matching is
# case-insensitive; falls back to a generic flag for any label not listed here.
_TERMINATION_ICON = {
    'time': '⌛',          # ⌛ hourglass
    'resignation': '\U0001F3F3',   # 🏳 white flag
    'checkmate': '♚',         # ♚ king
    'agreement': '\U0001F91D',     # 🤝 handshake
    'stalemate': '½',         # ½
    'insufficient material': '½',
    'repetition': '\U0001F501',    # 🔁
    '50-move rule': '\U0001F501',
    'abandonment': '\U0001F6AB',   # 🚫
}


def termination_icon(reason):
    return _TERMINATION_ICON.get((reason or '').strip().lower(), '\U0001F3C1')  # 🏁 fallback


@chess_bp.context_processor
def inject_helpers():
    return {
        'badge_for': badge_for, 'fmt_pct': fmt_pct, 'fmt1': fmt1, 'fmt_time_control': fmt_time_control,
        'accuracy_class': accuracy_class, 'cpl_class': cpl_class, 'blunder_class': blunder_class,
        'termination_icon': termination_icon, 'relative_date': relative_date,
    }


@chess_bp.route('/')
def index():
    return games_list()


GAMES_PAGE_SIZE = 100
GAMES_PAGE_SIZE_MAX = 200


@chess_bp.route('/games')
def games_list():
    total_games = len(D.all_games())
    rows = D.game_list_rows(limit=GAMES_PAGE_SIZE)
    return render_template('chess/games_list.html', active='games', rows=rows,
                           pending_rows=P.fetch_pending_rows(),
                           total_games=total_games, page_size=GAMES_PAGE_SIZE,
                           player_name=D.PLAYER_NAME)


@chess_bp.route('/games/refresh')
def games_refresh():
    """Pull-to-refresh backend for /games: page one, rebuilt. That means both a
    fresh chess.com check for games that exist but aren't analyzed yet, and the
    newest analyzed rows -- which pick up any data/games.pgn that's been rsynced
    in since page load for free, since every cache in chess_web.data keys off
    that file's mtime.

    `count` is the analyzed-row count only; the caller resets its infinite-scroll
    offset to it, and pending rows sit above that window without being part of it.
    """
    rows = D.game_list_rows(limit=GAMES_PAGE_SIZE)
    pending_rows = P.fetch_pending_rows(force=True)
    html = render_template('chess/_game_rows.html', rows=pending_rows + rows)
    return jsonify({'html': html, 'count': len(rows), 'pending_count': len(pending_rows),
                    'total_games': len(D.all_games())})


@chess_bp.route('/games/rows')
def games_rows():
    """Infinite-scroll backend for /games: one page of <tr> rows, newest-games-first,
    rendered server-side (same partial as the initial page) so there's no separate
    row-rendering logic duplicated in JS.
    """
    offset = request.args.get('offset', 0, type=int)
    limit = request.args.get('limit', GAMES_PAGE_SIZE, type=int)
    offset = max(0, offset)
    limit = max(1, min(limit, GAMES_PAGE_SIZE_MAX))

    rows = D.game_list_rows(limit=limit, offset=offset)
    html = render_template('chess/_game_rows.html', rows=rows)
    return jsonify({'html': html, 'count': len(rows)})


@chess_bp.route('/games/<int:game_id>')
def game_detail(game_id):
    game, moves = D.get_game(game_id)
    if game is None:
        abort(404)

    h = game.headers
    result = h.get('Result', '*')
    summary = D.build_summary(moves, len(moves), result, link=h.get('Link')) if moves else None
    player_color = D.player_side(h)
    # Show the tracked player's own pieces at the bottom, like every chess site does --
    # orientation is a bool (chess.WHITE=True/chess.BLACK=False under the hood), so this
    # stays plain True/False rather than importing chess here just for the constants.
    orientation = player_color != 'black'
    positions = B.render_ply_positions(game, moves=moves, size=BOARD_SIZE, orientation=orientation)
    eval_svg = C.eval_graph(summary.evaluation_data) if summary else None

    # Row-per-full-move table: pair MoveData with the ply indices its two
    # halfmoves land on in `positions` (ply 2n-1 = white's move n, ply 2n = black's).
    move_rows = []
    ply_badge = {}
    for m in (moves or []):
        white_badge = badge_for(m.assess_white)
        black_badge = badge_for(m.assess_black)
        move_rows.append({
            'data': m,
            'white_ply': m.move_number * 2 - 1,
            'black_ply': m.move_number * 2,
            'white_badge': white_badge,
            'black_badge': black_badge,
        })
        if m.white_move:
            ply_badge[m.move_number * 2 - 1] = white_badge
        if m.black_move:
            ply_badge[m.move_number * 2] = black_badge
    for p in positions:
        p['badge'] = ply_badge.get(p['ply'])

    # Chronological order (not priority) so the JS's next/prev-highlight buttons walk
    # the game in play order -- each row also carries the ply so the JS's range-matching
    # (current-highlight bar) and jump logic can use it directly.
    highlight_rows = []
    if summary:
        for hl in sorted(summary.highlights, key=lambda h: (h.move_number, 0 if h.is_white else 1)):
            highlight_rows.append({
                'move_number': hl.move_number, 'move_number_end': hl.move_number_end,
                'is_white': hl.is_white, 'priority': hl.priority,
                'move_notation': hl.move_notation, 'description': hl.description,
                'ply': hl.move_number * 2 - (1 if hl.is_white else 0),
            })

    player_result = D.player_result(result, player_color)
    termination = D.termination_reason(h)

    mistake_steps = []
    for i, m in enumerate(D.game_mistakes(game_id)):
        label = f"{m['move_number']}.{m['san']}" if m['is_white'] else f"{m['move_number']}...{m['san']}"
        ply = m['move_number'] * 2 - (1 if m['is_white'] else 0)
        mistake_steps.append({
            'index': i, 'ply': ply, 'label': label,
            'assess': m['assess'], 'cpl': m['cpl'], 'badge': badge_for(m['assess']),
        })

    white_quality_bar = D.quality_bar_for_stats(summary.white_stats) if summary else None
    black_quality_bar = D.quality_bar_for_stats(summary.black_stats) if summary else None

    return render_template(
        'chess/game_detail.html', active='games',
        game_id=game_id, headers=h, result=result,
        summary=summary, positions=positions, eval_svg=eval_svg, orientation=orientation,
        move_rows=move_rows, highlight_rows=highlight_rows,
        player_name=D.PLAYER_NAME, player_color=player_color, player_result=player_result,
        termination=termination, mistake_steps=mistake_steps,
        white_quality_bar=white_quality_bar, black_quality_bar=black_quality_bar,
    )


def _trend_x_label(g):
    date = (g.get('date') or '').strip().replace('?', '')
    return date if date else f"Game {g['game_id']}"


@chess_bp.route('/stats')
def stats():
    agg = D.aggregate_stats()

    trend = agg['trend']
    x_start = _trend_x_label(trend[0]) if trend else None
    x_end = _trend_x_label(trend[-1]) if trend else None

    # Rolling averages, not raw per-game values -- a single spiky game (e.g. one
    # blunder-fest) would otherwise dominate the line and drown out the trend. Window
    # scales with history length: a fixed 10-game window barely registers once there
    # are thousands of games squeezed into the same chart width.
    window = max(10, len(trend) // 50)
    accuracy_rolling = rolling_average([g['accuracy'] for g in trend], window)
    cpl_rolling = rolling_average([g['cpl'] for g in trend], window)

    accuracy_svg = C.trend_line(
        list(enumerate(accuracy_rolling)),
        y_min=0, y_max=100, y_fmt=lambda v: f'{v:.0f}%',
        x_start_label=x_start, x_end_label=x_end,
    ) if trend else None
    cpl_svg = C.trend_line(
        list(enumerate(cpl_rolling)),
        color_var='--serious', y_fmt=lambda v: f'{v:.0f}',
        x_start_label=x_start, x_end_label=x_end,
    ) if trend else None
    blunder_svg = C.trend_line(
        [(i, g['blunder_rate']) for i, g in enumerate(trend)],
        y_min=0, color_var='--critical', y_fmt=lambda v: f'{v:.0f}%',
        x_start_label=x_start, x_end_label=x_end,
    ) if trend else None

    return render_template(
        'chess/stats.html', active='stats',
        agg=agg, accuracy_svg=accuracy_svg, cpl_svg=cpl_svg, blunder_svg=blunder_svg,
        rolling_window=window,
    )


@chess_bp.route('/api/chat', methods=['POST'])
def api_chat():
    payload = request.get_json(force=True, silent=True) or {}
    game_id = payload.get('game_id')
    ply = payload.get('ply', 0)
    message = (payload.get('message') or '').strip()
    history = payload.get('history') or []

    if game_id is None or not message:
        return jsonify({'error': 'game_id and message are required'}), 400
    try:
        game_id = int(game_id)
        ply = int(ply)
    except (TypeError, ValueError):
        return jsonify({'error': 'game_id and ply must be integers'}), 400

    game, moves = D.get_game(game_id)
    if game is None:
        return jsonify({'error': 'game not found'}), 404

    summary = D.build_summary(moves, len(moves), game.headers.get('Result'), link=game.headers.get('Link')) if moves else None
    system_prompt = ai_chat.build_system_prompt(game, moves, summary, ply)
    reply, error = ai_chat.chat(system_prompt, history, message)
    if error:
        return jsonify({'error': error}), 503
    return jsonify({'reply': reply})


@chess_bp.route('/api/explain', methods=['POST'])
def api_explain():
    payload = request.get_json(force=True, silent=True) or {}
    game_id = payload.get('game_id')
    ply = payload.get('ply')

    if game_id is None or ply is None:
        return jsonify({'error': 'game_id and ply are required'}), 400
    try:
        game_id = int(game_id)
        ply = int(ply)
    except (TypeError, ValueError):
        return jsonify({'error': 'game_id and ply must be integers'}), 400

    game, moves = D.get_game(game_id)
    if game is None:
        return jsonify({'error': 'game not found'}), 404
    if not moves:
        return jsonify({'error': 'This game has no analysis data.'}), 400

    explanation, error = E.explain_move(game_id, game, moves, ply, game.headers.get('Result'))
    if error:
        return jsonify({'error': error}), 503
    return jsonify({'explanation': explanation})


@chess_bp.route('/api/game_review', methods=['POST'])
def api_game_review():
    payload = request.get_json(force=True, silent=True) or {}
    game_id = payload.get('game_id')

    if game_id is None:
        return jsonify({'error': 'game_id is required'}), 400
    try:
        game_id = int(game_id)
    except (TypeError, ValueError):
        return jsonify({'error': 'game_id must be an integer'}), 400

    game, moves = D.get_game(game_id)
    if game is None:
        return jsonify({'error': 'game not found'}), 404
    if not moves:
        return jsonify({'error': 'This game has no analysis data.'}), 400

    explanations, error = GR.review(game_id, game, moves)
    if error:
        return jsonify({'error': error}), 503
    return jsonify({'explanations': explanations})


@chess_bp.route('/api/sandbox/render', methods=['POST'])
def api_sandbox_render():
    payload = request.get_json(force=True, silent=True) or {}
    fen = (payload.get('fen') or '').strip()
    from_uci = payload.get('from')
    to_uci = payload.get('to')
    arrow_from = payload.get('arrow_from')
    arrow_to = payload.get('arrow_to')
    orientation = payload.get('orientation', True)

    if not fen:
        return jsonify({'error': 'fen is required'}), 400
    try:
        svg_data_uri = S.render_position(fen, from_uci, to_uci, size=BOARD_SIZE,
                                         arrow_from=arrow_from, arrow_to=arrow_to,
                                         orientation=orientation)
    except ValueError as e:
        return jsonify({'error': f'Invalid position or move: {e}'}), 400
    return jsonify({'svg_data_uri': svg_data_uri})


@chess_bp.route('/api/sandbox/suggest', methods=['POST'])
def api_sandbox_suggest():
    payload = request.get_json(force=True, silent=True) or {}
    fen = (payload.get('fen') or '').strip()

    if not fen:
        return jsonify({'error': 'fen is required'}), 400
    try:
        suggestion = S.suggest_move(fen)
    except ValueError as e:
        return jsonify({'error': f'Invalid position: {e}'}), 400
    except (RuntimeError, TimeoutError) as e:
        return jsonify({'error': f'Engine unavailable: {e}'}), 503
    return jsonify(suggestion)


@chess_bp.route('/api/sandbox/assess', methods=['POST'])
def api_sandbox_assess():
    payload = request.get_json(force=True, silent=True) or {}
    fen = (payload.get('fen') or '').strip()
    from_uci = payload.get('from')
    to_uci = payload.get('to')
    promotion = payload.get('promotion')

    if not fen or not from_uci or not to_uci:
        return jsonify({'error': 'fen, from and to are required'}), 400
    try:
        result = S.assess_move(fen, from_uci, to_uci, promotion)
    except ValueError as e:
        return jsonify({'error': f'Invalid position or move: {e}'}), 400
    except (RuntimeError, TimeoutError) as e:
        return jsonify({'error': f'Engine unavailable: {e}'}), 503
    result['badge'] = badge_for(result['assessment'])
    return jsonify(result)


@chess_bp.route('/api/opening_review', methods=['POST'])
def api_opening_review():
    payload = request.get_json(force=True, silent=True) or {}
    eco = (payload.get('eco') or '').strip()
    name = (payload.get('name') or '').strip()

    if not eco or not name:
        return jsonify({'error': 'eco and name are required'}), 400

    text, error = OR.review(eco, name)
    if error:
        return jsonify({'error': error}), 503
    return jsonify({'review': text})
