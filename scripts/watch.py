#!/usr/bin/env python3
"""One catch-up cycle: analyze any new Chess.com games, then push data/games.pgn
to the box serving the web app.

Meant to be run on a short interval by launchd (see
deploy/com.chessanalysis.watch.plist) on the Mac that has Stockfish and CPU to
spare. Analysis deliberately does not run on the server -- see README's "Why
analysis runs locally" -- so this is the mechanism that keeps the served
data/games.pgn current. The web app shows games that exist on Chess.com but
haven't reached it yet as "Not analyzed" rows (chess_web/pending.py); this is
what makes those rows eventually turn into real ones.

    scripts/watch.py                          # analyze only, no push
    scripts/watch.py --remote golf-vm         # analyze, then rsync if anything changed
    scripts/watch.py --remote golf-vm --limit 5

Sync is one-way, Mac -> server. The server never writes data/games.pgn, so
there is nothing to merge and nothing to clobber.
"""

from __future__ import annotations

import argparse
import fcntl
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_REMOTE_PATH = "/home/opc/woo_board/apps/chess_analysis/data/games.pgn"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze new Chess.com games and push them to the web host.")
    parser.add_argument("--username", default="sunny8751", help="Chess.com username (default: sunny8751)")
    parser.add_argument(
        "--remote",
        default=None,
        help="ssh host to rsync data/games.pgn to when new games were analyzed (e.g. golf-vm). "
        "Omit to analyze locally without pushing.",
    )
    parser.add_argument(
        "--remote-path",
        default=DEFAULT_REMOTE_PATH,
        help=f"Destination path on --remote (default: {DEFAULT_REMOTE_PATH})",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Cap how many of the most recent games one cycle will consider (default: all new ones)",
    )
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "data" / "games.pgn"),
        help="PGN to analyze into and push (default: data/games.pgn)",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="Interpreter used to run scripts/backfill.py (default: the one running this script)",
    )
    parser.add_argument(
        "--backfill-arg",
        action="append",
        default=[],
        dest="backfill_args",
        help="Extra argument to pass through to scripts/backfill.py; repeatable "
        "(e.g. --backfill-arg=--movetime --backfill-arg=200)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_path = Path(args.output)

    # Single-flight. chess_core.store.save_game() appends with a plain open("a")
    # and no locking, so two overlapping cycles would interleave their writes
    # into one corrupt game. launchd will happily start a second copy while the
    # first is still analyzing (a cycle can outlast the interval), so this is a
    # real collision, not a theoretical one. flock releases on exit, including
    # a crash, so a dead run can't wedge the loop.
    lock_path = output_path.parent / ".watch.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = lock_path.open("w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"[{_stamp()}] another cycle is still running; skipping this one.")
        return 0

    size_before = output_path.stat().st_size if output_path.exists() else 0

    cmd = [
        args.python,
        str(REPO_ROOT / "scripts" / "backfill.py"),
        "--username", args.username,
        "--output", str(output_path),
        "--since-latest",
    ]
    if args.limit is not None:
        cmd += ["--limit", str(args.limit)]
    cmd += args.backfill_args

    print(f"[{_stamp()}] $ {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(f"[{_stamp()}] backfill failed (exit {result.returncode}); not pushing.", file=sys.stderr)
        return result.returncode

    size_after = output_path.stat().st_size if output_path.exists() else 0
    if size_after == size_before:
        print(f"[{_stamp()}] no new games; nothing to push.")
        return 0

    grew = size_after - size_before
    print(f"[{_stamp()}] data/games.pgn grew by {grew} bytes.")

    if not args.remote:
        return 0
    return _push(output_path, args.remote, args.remote_path)


def _push(output_path: Path, remote: str, remote_path: str) -> int:
    """rsync games.pgn to the web host.

    No --inplace: rsync's default is write-a-temp-then-rename, so a request
    being served on the other end reads either the old file or the new one,
    never a half-written mix. The web app's caches all key off this file's
    mtime, so the rename is also what makes new games appear there.
    """
    dest = f"{remote}:{remote_path}"
    cmd = ["rsync", "-az", "--partial", str(output_path), dest]
    print(f"[{_stamp()}] $ {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(f"[{_stamp()}] rsync to {dest} failed (exit {result.returncode}).", file=sys.stderr)
        return result.returncode
    print(f"[{_stamp()}] pushed to {dest}.")
    return 0


def _stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


if __name__ == "__main__":
    sys.exit(main())
