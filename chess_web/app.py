"""Web front end for chess_analysis: game list, per-game report + replay
viewer + AI chat, and an aggregate player-stats page.

Standalone: run via scripts/serve.py (Flask dev server on :8766 by default).
Also mountable as a Blueprint inside another Flask app (WooBoard, the same
way golf_analysis's golf_bp is mounted there) -- `chess_bp` is registered
under a URL prefix in that case, and every internal `url_for` here is
blueprint-relative so it works either way.
"""

from __future__ import annotations

from flask import Blueprint, abort, jsonify, render_template, request

from chess_web import ai_chat
from chess_web import board as B
from chess_web import charts as C
from chess_web import data as D

chess_bp = Blueprint('chess', __name__, template_folder='templates')

BOARD_SIZE = 400

# Move-classification -> badge dot color, reusing chess/base.html's status
# palette (good/warning/serious/critical) so this reads consistently with
# golf_analysis's badges when both are mounted in WooBoard.
_ASSESS_BADGE = {
    'Blunder': 'critical',
    'Mistake': 'serious',
    'Miss': 'serious',
    'Inaccuracy': 'warning',
    'Good Move': 'good',
    'Best Move': 'good',
    'Book Move': 'muted',
}


def badge_for(assessment):
    if not assessment:
        return 'muted'
    if assessment.startswith('Brilliant'):
        return 'good'
    return _ASSESS_BADGE.get(assessment, 'muted')


def fmt_pct(v):
    return '—' if v is None else f'{v:.1f}'


def fmt1(v):
    return '—' if v is None else f'{v:.1f}'


@chess_bp.context_processor
def inject_helpers():
    return {'badge_for': badge_for, 'fmt_pct': fmt_pct, 'fmt1': fmt1}


@chess_bp.route('/')
def index():
    return games_list()


@chess_bp.route('/games')
def games_list():
    rows = D.game_list_rows()
    return render_template('chess/games_list.html', active='games', rows=rows,
                           player_name=D.PLAYER_NAME)


@chess_bp.route('/games/<int:game_id>')
def game_detail(game_id):
    game, moves = D.get_game(game_id)
    if game is None:
        abort(404)

    h = game.headers
    result = h.get('Result', '*')
    summary = D.build_summary(moves, len(moves), result) if moves else None
    positions = B.render_ply_positions(game, size=BOARD_SIZE)
    eval_svg = C.eval_graph(summary.evaluation_data) if summary else None

    # Row-per-full-move table: pair MoveData with the ply indices its two
    # halfmoves land on in `positions` (ply 2n-1 = white's move n, ply 2n = black's).
    move_rows = []
    for m in (moves or []):
        move_rows.append({
            'data': m,
            'white_ply': m.move_number * 2 - 1,
            'black_ply': m.move_number * 2,
            'white_badge': badge_for(m.assess_white),
            'black_badge': badge_for(m.assess_black),
        })

    highlights_by_phase = {'opening': [], 'middlegame': [], 'endgame': []}
    if summary:
        for hl in summary.highlights:
            if hl.move_number <= summary.opening_end:
                highlights_by_phase['opening'].append(hl)
            elif hl.move_number < summary.middlegame_end:
                highlights_by_phase['middlegame'].append(hl)
            else:
                highlights_by_phase['endgame'].append(hl)

    return render_template(
        'chess/game_detail.html', active='games',
        game_id=game_id, headers=h, result=result,
        summary=summary, positions=positions, eval_svg=eval_svg,
        move_rows=move_rows, highlights_by_phase=highlights_by_phase,
        player_name=D.PLAYER_NAME,
    )


@chess_bp.route('/stats')
def stats():
    agg = D.aggregate_stats()

    accuracy_svg = C.trend_line(
        [(i, g['accuracy']) for i, g in enumerate(agg['trend'])],
        y_min=0, y_max=100,
    ) if agg['trend'] else None
    cpl_svg = C.trend_line(
        [(i, g['cpl']) for i, g in enumerate(agg['trend'])],
        color_var='--serious',
    ) if agg['trend'] else None

    return render_template(
        'chess/stats.html', active='stats',
        agg=agg, accuracy_svg=accuracy_svg, cpl_svg=cpl_svg,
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

    summary = D.build_summary(moves, len(moves), game.headers.get('Result')) if moves else None
    system_prompt = ai_chat.build_system_prompt(game, moves, summary, ply)
    reply, error = ai_chat.chat(system_prompt, history, message)
    if error:
        return jsonify({'error': error}), 503
    return jsonify({'reply': reply})
