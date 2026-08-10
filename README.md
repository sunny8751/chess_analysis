# chess_analysis

Engine analysis of my Chess.com games (username `sunny8751`): per-game reports
(eval, move classification, CPL, opening, tactical/positional highlights) plus
an aggregated player-stats view across everything analyzed, with an AI chat
panel for discussing a position.

Heavily built on [`pguntermann/CARA`](https://github.com/pguntermann/CARA)
(GPL-3.0), vendored as a git submodule at `vendor/CARA`. CARA is a PyQt6
desktop app, not a library, but its `app/services`/`app/models` layer turned
out to be almost entirely plain Python (python-chess + `requests` + a
subprocess-based UCI/Stockfish driver) — this project imports that layer
directly rather than reimplementing engine analysis, PGN handling, move
classification, opening lookup, or the 44-rule game-highlight detector.
**Because of that, this repo is itself GPL-3.0** (see `vendor/CARA/LICENSE`) —
importing GPL code directly makes this a derivative work.

## Layout

```
chess_core/       headless adapter around CARA's app.services/app.models layer
  cara.py           puts vendor/CARA on sys.path, loads CARA's real config.json
  engine.py         synchronous Stockfish driver (CARA's UCICommunicationService, no Qt)
  analyze.py        GameAnalyzer: walks a game, drives the engine, builds MoveData + GameSummary
  store.py          save/load analyzed games to data/games.pgn (CARA's own PGN-tag storage format)
chess_web/        Flask Blueprint (chess_bp) - game list, per-game report + replay, stats, AI chat
  templates/chess/  base.html + games_list/game_detail/stats, same design tokens as golf_analysis
scripts/
  backfill.py       fetch + analyze games from Chess.com for a username, write data/games.pgn
  serve.py          standalone dev server (chess_web mounted at /)
vendor/CARA/       git submodule -> pguntermann/CARA (GPL-3.0)
data/              gitignored - data/games.pgn is the "database" (analyzed PGN with embedded tags)
```

## Setup

```sh
git clone --recurse-submodules git@github.com:sunny8751/chess_analysis.git
cd chess_analysis
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
brew install stockfish   # or your platform's package manager
```

## Backfill / refresh

Analysis (Stockfish) runs **locally only** — never on the server that serves
the web app, to keep it lightweight. See "Architecture" below.

```sh
.venv/bin/python scripts/backfill.py --username sunny8751          # every historical game, no cap
.venv/bin/python scripts/backfill.py --username sunny8751 --limit 20   # just the most recent 20, for testing
```

Flags: `--depth` (default 16), `--movetime` (default 400ms/position),
`--stockfish` (path override), `--threads`, `--output` (default
`data/games.pgn`). Safe to re-run — already-analyzed games are skipped by
default (`--no-skip-existing` to force re-analysis).

At `sunny8751`'s current volume (~4,800 games as of the first backfill run,
~15-20s/game at the default depth/movetime) a full backfill takes a long
time — expect it to run for hours, not minutes. It's resumable: interrupt and
re-run any time, already-analyzed games aren't redone.

## Web app

```sh
.venv/bin/python scripts/serve.py         # binds 0.0.0.0:8766
```

- **Games** (`/games`) - every analyzed game: opponent, result, date,
  opening, both players' accuracy.
- **Game report** (`/games/<id>`) - full per-move breakdown (eval,
  classification, CPL, best-move-if-different), a click-through board replay
  (server-rendered SVG per ply via `python-chess`, no JS chess engine), an
  evaluation graph, tactical/positional highlights grouped by phase, and an
  AI chat panel scoped to the position you're viewing.
- **Stats** (`/stats`) - aggregate across every analyzed game: accuracy/CPL
  trend over time, move-quality distribution, openings breakdown, phase
  performance.

Same mounting convention as `golf_analysis`: `chess_bp` is a Blueprint with
every internal `url_for` written blueprint-relative, so it runs standalone
here (`scripts/serve.py`) or mounted inside another Flask app (WooBoard)
without changes. `{% if hub %}` in `chess/base.html` shows hub chrome (home
button, project switcher) only when mounted; silent when run standalone.

### Deploying (live site runs via WooBoard, not standalone)

`scripts/serve.py` above is for local dev only. The actual live site is
`chess_bp` mounted inside `../woo_board` (`sunny8751/woo_board`), which runs
as the `wooboard-web` systemd service on an Oracle Cloud VM reachable only
over Tailscale — see `woo_board`'s own README for the one-time VM setup.
This repo is pulled into `woo_board` as a git submodule at
`apps/chess_analysis`, so a change here isn't live until it's threaded
through that submodule pointer and the VM picks it up:

```sh
# 1. here: push whatever you want live
git push origin main

# 2. in woo_board: bump the submodule pointer to this repo's new HEAD, commit, push
cd ../woo_board
git submodule update --remote apps/chess_analysis
git add apps/chess_analysis && git commit -m "Bump chess_analysis: <what changed>"
git push origin main

# 3. on the VM (over Tailscale, user `opc`)
ssh opc@<oracle-vm-tailscale-ip>
cd woo_board && git pull && git submodule update --init --recursive
sudo systemctl restart wooboard-web
```

### AI chat

Server-side, using the official `anthropic` Python SDK (`claude-opus-5`) -
**not** CARA's own `ai_service.py`, which hand-rolls raw HTTP for its
multi-provider desktop use case; this project only targets Anthropic, so it
uses the real SDK. Reads `ANTHROPIC_API_KEY` from the environment - unset, it
fails closed with a clear "AI chat isn't configured" error rather than a
stack trace, and the rest of the app works fine without it.

## Architecture: why analysis runs locally, not on the server

Full-game Stockfish analysis is CPU-heavy; the web app is meant to run on a
lightweight always-on host. So the split is:

```
Local machine (this repo, wherever it's cloned)
  scripts/backfill.py -> Chess.com API -> Stockfish analysis -> data/games.pgn
                                                                       |
                                                          rsync/scp (not yet automated)
                                                                       v
                                                    Server: data/games.pgn (read-only)
                                                    scripts/serve.py serves it
```

The server never runs Stockfish and never calls the Chess.com API directly -
it only reads whatever `data/games.pgn` was last synced to it. Keeping
`data/` fresh on a schedule (fetch new games, analyze the delta, sync) isn't
automated yet - `scripts/backfill.py --limit N` run periodically covers it
manually for now.

## License

GPL-3.0, inherited from `vendor/CARA` (see above). `vendor/CARA/LICENSE` has
the full text.
