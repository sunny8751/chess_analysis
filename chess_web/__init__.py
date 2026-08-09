"""chess_web: Flask blueprint web layer for chess_analysis.

Mirrors the golf_analysis / golf_web convention in the WooBoard hub repo: a
Blueprint (`chess_bp`) with every internal link built via blueprint-relative
`url_for('.xxx')`, so the same code works standalone (see scripts/serve.py)
or mounted under a prefix inside another Flask app (WooBoard).

Named `chess_web`, not `chess`, for the same reason `chess_core` isn't named
`chess`: avoid shadowing the `python-chess` package (`import chess`) that
vendor/CARA and chess_core both depend on. No submodule in this package is
named `chess.py` either -- verified by hand when this package was created.
"""
