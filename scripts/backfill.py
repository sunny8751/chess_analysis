#!/usr/bin/env python3
"""Fetch Chess.com games and analyze them with Stockfish, storing results
as CARA-format PGN tags in data/games.pgn.

Usage:
    scripts/backfill.py                          # fetch + analyze ALL games for --username
    scripts/backfill.py --limit 5                # only the 5 most recent games
    scripts/backfill.py --depth 16 --movetime 400 # engine limits per position (both apply; first to hit wins)

Pipeline:
    1. chess_core.cara.load_config()                  -- CARA's real config.json
    2. OnlineImportService.import_chesscom_games(...)  -- fetch raw PGNs from api.chess.com
    3. chess_core.engine.Engine(stockfish_path)         -- one persistent Stockfish process
    4. chess_core.analyze.GameAnalyzer.analyze_game()  -- per-move engine analysis + CARA MoveData/GameSummary
    5. chess_core.store.save_game()                    -- append CARAAnalysisData-tagged PGN to data/games.pgn
"""

from __future__ import annotations

import argparse
import io
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from chess_core import cara, store  # noqa: E402
from chess_core.analyze import GameAnalyzer  # noqa: E402
from chess_core.engine import Engine  # noqa: E402

import chess.pgn  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch and analyze Chess.com games into data/games.pgn.")
    parser.add_argument("--username", default="sunny8751", help="Chess.com username (default: sunny8751)")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Only analyze the N most recent games (default: all historical games)",
    )
    parser.add_argument(
        "--depth", type=int, default=16, help="Engine search depth per position, 0 = no depth cap (default: 16)"
    )
    parser.add_argument(
        "--movetime",
        type=int,
        default=400,
        help="Max milliseconds per position, 0 = no time cap (default: 400). "
        "If both --depth and --movetime are nonzero, whichever limit is hit first stops the search.",
    )
    parser.add_argument(
        "--stockfish",
        default=str(cara.stockfish_default_path()),
        help="Path to the Stockfish (or any UCI engine) binary",
    )
    parser.add_argument("--threads", type=int, default=2, help="Engine Threads option (default: 2)")
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "data" / "games.pgn"),
        help="Output PGN path (default: data/games.pgn)",
    )
    parser.add_argument(
        "--no-skip-existing",
        dest="skip_existing",
        action="store_false",
        default=True,
        help="Re-analyze and re-append games even if a game with the same [Link] tag is already in --output",
    )
    parser.add_argument(
        "--analysis-timeout",
        type=float,
        default=30.0,
        help="Per-position engine timeout in seconds, as a safety net (default: 30.0)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    cara.ensure_cara_on_path()
    from app.services.online_import_service import OnlineImportService

    config = cara.load_config()

    if not Path(args.stockfish).exists():
        print(f"ERROR: Stockfish binary not found at {args.stockfish}", file=sys.stderr)
        sys.exit(1)

    print(f"Fetching Chess.com games for '{args.username}'...")
    ok, message, pgn_list = OnlineImportService.import_chesscom_games(args.username, max_games=None)
    print(f"  Chess.com API: {message}")
    if not ok:
        print(f"ERROR: could not fetch games for '{args.username}': {message}", file=sys.stderr)
        sys.exit(1)
    if not pgn_list:
        print(f"No games found for '{args.username}'.", file=sys.stderr)
        sys.exit(1)

    print(f"Fetched {len(pgn_list)} total historical game(s) (chronological, oldest first).")

    if args.limit is not None:
        pgn_list = pgn_list[-args.limit :]
        print(f"--limit {args.limit}: keeping the {len(pgn_list)} most recent game(s).")

    output_path = Path(args.output)

    existing_links = set()
    if args.skip_existing and output_path.exists():
        for existing_game, _moves in store.load_games(output_path):
            link = existing_game.headers.get("Link")
            if link:
                existing_links.add(link)
        if existing_links:
            print(f"{len(existing_links)} already-analyzed game(s) found in {output_path}; duplicates will be skipped.")

    engine = Engine(args.stockfish, threads=args.threads, multipv=3, identifier="backfill")
    print(f"Starting engine: {args.stockfish} (threads={args.threads}, depth={args.depth}, movetime={args.movetime}ms)")
    engine.start()

    analyzer = GameAnalyzer(engine, config, depth=args.depth, movetime=args.movetime, analysis_timeout_s=args.analysis_timeout)

    analyzed = 0
    skipped = 0
    failed = 0
    overall_start = time.time()

    try:
        for i, pgn_text in enumerate(pgn_list, start=1):
            game = chess.pgn.read_game(io.StringIO(pgn_text))
            if game is None:
                print(f"[{i}/{len(pgn_list)}] Skipping unparseable PGN.")
                failed += 1
                continue

            link = game.headers.get("Link", "")
            white = game.headers.get("White", "?")
            black = game.headers.get("Black", "?")
            result = game.headers.get("Result", "*")
            date = game.headers.get("Date", "????.??.??")

            if args.skip_existing and link and link in existing_links:
                print(f"[{i}/{len(pgn_list)}] Skip (already analyzed): {date} {white} vs {black} ({result})")
                skipped += 1
                continue

            t0 = time.time()
            try:
                moves, summary = analyzer.analyze_game(game, game_result=result)
            except Exception as e:
                elapsed = time.time() - t0
                print(f"[{i}/{len(pgn_list)}] FAILED after {elapsed:.1f}s: {date} {white} vs {black}: {e}")
                failed += 1
                continue
            elapsed = time.time() - t0

            store.save_game(output_path, pgn_text, moves, config)

            sample = next((m for m in moves if m.eval_white), None) or next((m for m in moves if m.eval_black), None)
            sample_str = f", sample eval (move {sample.move_number}): {sample.eval_white or sample.eval_black}" if sample else ""

            print(
                f"[{i}/{len(pgn_list)}] Analyzed: {date} {white} vs {black} ({result}), "
                f"{len(moves)} full move(s), {elapsed:.1f}s, "
                f"white accuracy={summary.white_stats.accuracy:.1f}% black accuracy={summary.black_stats.accuracy:.1f}%"
                f"{sample_str}"
            )
            analyzed += 1
    finally:
        engine.close()

    total_elapsed = time.time() - overall_start
    print(
        f"\nDone in {total_elapsed:.1f}s. Analyzed {analyzed}, skipped {skipped}, failed {failed} "
        f"(of {len(pgn_list)} considered). Output: {output_path}"
    )


if __name__ == "__main__":
    main()
