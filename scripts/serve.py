#!/usr/bin/env python3
"""Serve chess_web standalone with Flask's dev server, for local testing.

chess_web/app.py exposes its routes as a Blueprint (so it can also be
mounted inside WooBoard's hub app later, the same way golf_analysis's
golf_bp is) -- this wraps that blueprint in a standalone Flask app at the
root path.

    scripts/serve.py            # binds 0.0.0.0:8766
    scripts/serve.py 9000        # custom port
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from flask import Flask  # noqa: E402

from chess_web.app import chess_bp  # noqa: E402

app = Flask(__name__)
app.register_blueprint(chess_bp)
# Werkzeug's reloader only restarts on .py changes, and Flask otherwise caches
# compiled Jinja templates in memory -- without this, template-only edits
# (like tweaking game_detail.html) never show up without a manual restart.
app.config['TEMPLATES_AUTO_RELOAD'] = True

if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    print(f'serving on http://0.0.0.0:{port}')
    # use_reloader restarts the process on source changes; use_debugger stays
    # off since this binds 0.0.0.0 and Werkzeug's interactive debugger would
    # otherwise let anyone who can reach the port execute arbitrary code.
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=True, use_debugger=False)
