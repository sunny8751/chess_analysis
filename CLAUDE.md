# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Engine analysis of Chess.com games (username `sunny8751`): per-game reports
(eval, move classification, CPL, opening, tactical/positional highlights)
plus an aggregated player-stats view, with an AI chat panel for discussing a
position. Read `README.md` first - it's the primary source of truth (layout,
backfill, web app, deploy, license) and is kept up to date; this file is
orientation on top of it, not a replacement.

Heavily built on [`pguntermann/CARA`](https://github.com/pguntermann/CARA)
(GPL-3.0), vendored as a git submodule at `vendor/CARA`. CARA is a PyQt6
desktop app, not a library, but its `app/services`/`app/models` layer is
almost entirely plain Python (python-chess + `requests` + a subprocess-based
UCI/Stockfish driver) - this project imports that layer directly rather than
reimplementing engine analysis, PGN handling, move classification, opening
lookup, or the 44-rule game-highlight detector. **Because of that, this repo
is itself GPL-3.0** (see `vendor/CARA/LICENSE`) - importing GPL code
directly makes this a derivative work.

This repo is also consumed as a git submodule by `woo_board`, which mounts
`chess_web.app.chess_bp` as a Flask Blueprint under `/chess` in its own hub
process - that's how the live site actually runs (see "Deploying" below).

## Commands

```sh
# Setup
git clone --recurse-submodules git@github.com:sunny8751/chess_analysis.git
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
brew install stockfish   # or your platform's package manager

# Backfill / refresh (local only - see "Architecture" below)
.venv/bin/python scripts/backfill.py --username sunny8751              # every historical game, no cap
.venv/bin/python scripts/backfill.py --username sunny8751 --limit 20   # most recent 20, for testing
# other flags: --depth (16), --movetime (400ms/position), --stockfish (path
# override), --threads, --output (data/games.pgn), --no-skip-existing,
# --since-latest (fetch only archives newer than the newest analyzed game)

# One catch-up cycle: analyze the delta, then rsync games.pgn to the web host.
# Run every 60s by deploy/com.chessanalysis.watch.plist (launchd, on the Mac).
.venv/bin/python scripts/watch.py --remote golf-vm

# Web app (standalone dev server)
.venv/bin/python scripts/serve.py         # binds 0.0.0.0:8766
```

Note there is **no `.venv` in this repo** in the woo_board submodule checkout —
use woo_board's (`../../.venv/bin/python`), which has python-chess and requests.

There is no test suite, linter, or build step configured in this repo.
Backfilling `sunny8751`'s full history (~4,800 games) takes hours at
default depth/movetime; it's resumable - already-analyzed games are skipped
on re-run.

## Architecture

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

- **No PyQt6, despite vendoring a PyQt6 app**: several of CARA's
  `app.models` modules (e.g. `moveslist_model.py`) mix a plain data class
  actually used here (`MoveData`) into the same file as an unrelated
  `QAbstractTableModel` class, so importing those files at all would
  otherwise require PyQt6 installed. `chess_core/cara.py` pre-registers
  Qt-free ports of those plain classes (`chess_core/qt_free_models.py`) in
  `sys.modules` *before* anything can import the real files, so PyQt6 is
  never touched. This matters because PyQt6 has no aarch64 Linux wheel and
  can't install on the ARM deploy VM at all - don't "fix" this by trying to
  import CARA's model files directly.
- **Why analysis runs locally, not on the server**: full-game Stockfish
  analysis is CPU-heavy and the deploy VM has **one core** shared with
  golf_analysis. `scripts/backfill.py` (local machine) fetches from the
  Chess.com API, runs Stockfish, and writes `data/games.pgn`.
  `scripts/watch.py` wraps that into one catch-up cycle and rsyncs the file
  to the server when it grew; `deploy/com.chessanalysis.watch.plist` runs it
  every 60s via launchd. Sync is **one-way, Mac -> VM** - the server never
  writes `games.pgn`, so don't add a reverse sync or the analyzed history
  gets clobbered. Don't "optimize" this by moving backfill onto the VM.
- **The server does touch Stockfish and the Chess.com API, narrowly.** Two
  exceptions to the above, both deliberate: `chess_web/engine_pool.py` runs a
  single shared Stockfish for one-off *positions* ("Explain this move", "Try
  moves"), and `chess_web/pending.py` calls the Chess.com API to list games
  that exist but aren't analyzed yet, shown as greyed-out "Not analyzed" rows
  on `/games` (pull down to refresh). `pending.py` is TTL-cached and **fails
  closed** - a Chess.com outage must degrade to "no pending rows", never break
  the list, so keep its broad `except` broad.
- **Blueprint mounting**: same convention as `golf_analysis` - `chess_bp`
  has every internal `url_for` written blueprint-relative, so it runs
  standalone (`scripts/serve.py`) or mounted inside another Flask app
  (WooBoard) unchanged. `{% if hub %}` in `chess/base.html` shows hub chrome
  (home button, project switcher) only when mounted; silent standalone.
- **AI chat** (`chess_web/ai_chat.py`) - server-side, using the official
  `anthropic` Python SDK (`claude-opus-5`), **not** CARA's own
  `ai_service.py` (which hand-rolls raw HTTP for its multi-provider desktop
  use case - this project only targets Anthropic). Reads
  `ANTHROPIC_API_KEY` from the environment; unset, it fails closed with a
  clear "AI chat isn't configured" error rather than a stack trace, and the
  rest of the app works fine without it.

## Deploying

The live site is not `scripts/serve.py` here - it's `chess_bp` mounted
inside `../woo_board`, running as the `wooboard-web` systemd service on an
Oracle Cloud VM reachable only over Tailscale. A change here isn't live
until threaded through the submodule pointer:

```sh
# 1. here: push whatever you want live
git push origin main

# 2. in woo_board: bump the submodule pointer, commit, push
cd ../woo_board
git submodule update --remote apps/chess_analysis
git add apps/chess_analysis && git commit -m "Bump chess_analysis: <what changed>"
git push origin main

# 3. on the VM (over Tailscale, user opc)
ssh opc@<oracle-vm-tailscale-ip>
cd woo_board && git pull && git submodule update --init --recursive
sudo systemctl restart wooboard-web
```

(In practice, prefer `woo_board`'s own `./bin/deploy` over doing steps 2-3 by hand.)

## License

GPL-3.0, inherited from `vendor/CARA` (see above). `vendor/CARA/LICENSE` has
the full text.
