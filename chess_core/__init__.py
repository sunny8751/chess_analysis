"""chess_core: the non-web analysis core for chess_analysis.

Wraps vendor/CARA's Qt-free services (engine driving, move analysis, game
summary, opening/book lookups, PGN-tag storage) into a plain synchronous
Python API that a Flask layer (or a CLI script) can call directly.

Named `chess_core` (not `chess`) to avoid shadowing the `python-chess`
library that vendor/CARA imports as `import chess`. See cara.py's module
docstring for the empirical proof.
"""
