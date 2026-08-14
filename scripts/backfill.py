#!/usr/bin/env python3
"""Fetch Chess.com games and analyze them with Stockfish, storing results
as CARA-format PGN tags in data/games.pgn.

Usage:
    scripts/backfill.py                          # fetch + analyze ALL games for --username
    scripts/backfill.py --limit 5                # only the 5 most recent games
    scripts/backfill.py --depth 16 --movetime 400 # engine limits per position (both apply; first to hit wins)
    scripts/backfill.py --workers 4              # 4 parallel Stockfish engines, one per worker process
    scripts/backfill.py --since-latest           # only fetch archives newer than what's already analyzed

Pipeline:
    1. chess_core.cara.load_config()                  -- CARA's real config.json
    2. OnlineImportService.import_chesscom_games(...)  -- fetch raw PGNs from api.chess.com
    3. chess_core.engine.Engine(stockfish_path)         -- one persistent Stockfish process per worker
    4. chess_core.analyze.GameAnalyzer.analyze_game()  -- per-move engine analysis + CARA MoveData/GameSummary
    5. chess_core.store.save_game()                    -- append CARAAnalysisData-tagged PGN to data/games.pgn
       (each worker appends to its own temp file; the parent merges them into --output once all workers finish)
"""

from __future__ import annotations

import argparse
import datetime
import io
import multiprocessing as mp
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
    parser.add_argument("--threads", type=int, default=2, help="Engine Threads option, per worker (default: 2)")
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of parallel worker processes, each running its own Stockfish engine "
        "(default: 1 = sequential). Games are split into contiguous chunks, one per worker; "
        "total CPU threads used is roughly workers * --threads, so pick a combo that fits your "
        "machine's core count.",
    )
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
    parser.add_argument(
        "--since-latest",
        action="store_true",
        help="Only fetch games from the newest already-analyzed game's month onward, instead of "
        "every archive Chess.com has. Cuts a catch-up run's fetch from one request per monthly "
        "archive to two. Used by scripts/watch.py; harmless but pointless on a first-ever run.",
    )
    return parser.parse_args()


_DATE_RE = re.compile(rb'^\[(?:UTC)?Date "(\d{4}\.\d{2}\.\d{2})"\]', re.MULTILINE)
_LINK_RE = re.compile(rb'^\[Link "([^"]+)"\]', re.MULTILINE)


def scan_existing(path: Path) -> Tuple[set, Optional[str]]:
    """(every stored [Link], newest "YYYY.MM.DD" Date) from an analyzed PGN.

    A regex pass over the raw bytes rather than store.load_games(), which
    gunzips and JSON-decodes each game's CARAAnalysisData tag just to reach its
    headers -- seconds of work per run once the file holds thousands of games,
    and scripts/watch.py pays it every cycle.
    """
    if not path.exists():
        return set(), None
    blob = path.read_bytes()
    links = {m.group(1).decode("utf-8", "replace") for m in _LINK_RE.finditer(blob)}
    dates = [m.group(1).decode("ascii") for m in _DATE_RE.finditer(blob)]
    return links, (max(dates) if dates else None)


def _classify_games(
    pgn_list: List[str], existing_links: set, skip_existing: bool
) -> Tuple[List[Dict[str, Any]], int, int]:
    """Parse every fetched PGN once; split into games to analyze vs. already-analyzed.

    Returns (to_process, skip_count, parse_fail_count). Each entry in to_process is a
    plain dict (picklable, for handing off to worker processes): index/total for
    progress labels, the raw pgn_text, and the headers needed for logging.
    """
    to_process: List[Dict[str, Any]] = []
    skip_count = 0
    parse_fail_count = 0
    total = len(pgn_list)

    for i, pgn_text in enumerate(pgn_list, start=1):
        game = chess.pgn.read_game(io.StringIO(pgn_text))
        if game is None:
            print(f"[{i}/{total}] Skipping unparseable PGN.")
            parse_fail_count += 1
            continue

        link = game.headers.get("Link", "")
        white = game.headers.get("White", "?")
        black = game.headers.get("Black", "?")
        result = game.headers.get("Result", "*")
        date = game.headers.get("Date", "????.??.??")

        if skip_existing and link and link in existing_links:
            print(f"[{i}/{total}] Skip (already analyzed): {date} {white} vs {black} ({result})")
            skip_count += 1
            continue

        to_process.append(
            {
                "index": i,
                "total": total,
                "pgn_text": pgn_text,
                "white": white,
                "black": black,
                "result": result,
                "date": date,
            }
        )

    return to_process, skip_count, parse_fail_count


def _analyze_one(analyzer: GameAnalyzer, output_path: Path, config: Dict[str, Any], item: Dict[str, Any], label: str = "") -> bool:
    """Analyze one game and append it to output_path. Returns True on success."""
    i, total = item["index"], item["total"]
    pgn_text, white, black, result, date = item["pgn_text"], item["white"], item["black"], item["result"], item["date"]

    game = chess.pgn.read_game(io.StringIO(pgn_text))

    t0 = time.time()
    try:
        moves, summary = analyzer.analyze_game(game, game_result=result)
    except Exception as e:
        elapsed = time.time() - t0
        print(f"[{i}/{total}]{label} FAILED after {elapsed:.1f}s: {date} {white} vs {black}: {e}")
        return False
    elapsed = time.time() - t0

    store.save_game(output_path, pgn_text, moves, config)

    sample = next((m for m in moves if m.eval_white), None) or next((m for m in moves if m.eval_black), None)
    sample_str = f", sample eval (move {sample.move_number}): {sample.eval_white or sample.eval_black}" if sample else ""

    print(
        f"[{i}/{total}]{label} Analyzed: {date} {white} vs {black} ({result}), "
        f"{len(moves)} full move(s), {elapsed:.1f}s, "
        f"white accuracy={summary.white_stats.accuracy:.1f}% black accuracy={summary.black_stats.accuracy:.1f}%"
        f"{sample_str}"
    )
    return True


def _run_sequential(to_process: List[Dict[str, Any]], args: argparse.Namespace, config: Dict[str, Any]) -> Tuple[int, int]:
    engine = Engine(args.stockfish, threads=args.threads, multipv=3, identifier="backfill")
    print(f"Starting engine: {args.stockfish} (threads={args.threads}, depth={args.depth}, movetime={args.movetime}ms)")
    engine.start()
    analyzer = GameAnalyzer(engine, config, depth=args.depth, movetime=args.movetime, analysis_timeout_s=args.analysis_timeout)

    analyzed = failed = 0
    try:
        for item in to_process:
            if _analyze_one(analyzer, Path(args.output), config, item):
                analyzed += 1
            else:
                failed += 1
    finally:
        engine.close()

    return analyzed, failed


def _worker_main(
    worker_id: int,
    chunk: List[Dict[str, Any]],
    stockfish_path: str,
    threads: int,
    depth: int,
    movetime: int,
    analysis_timeout: float,
    temp_output_path: str,
    config: Dict[str, Any],
    result_queue: "mp.Queue",
) -> None:
    label = f" (w{worker_id})"
    print(f"[w{worker_id}] Starting engine (threads={threads}, {len(chunk)} game(s) assigned)")

    engine = Engine(stockfish_path, threads=threads, multipv=3, identifier=f"backfill-w{worker_id}")
    engine.start()
    analyzer = GameAnalyzer(engine, config, depth=depth, movetime=movetime, analysis_timeout_s=analysis_timeout)

    analyzed = failed = 0
    try:
        for item in chunk:
            if _analyze_one(analyzer, Path(temp_output_path), config, item, label=label):
                analyzed += 1
            else:
                failed += 1
    finally:
        engine.close()

    result_queue.put((worker_id, analyzed, failed))


def _merge_worker_files(temp_paths: List[Path], output_path: Path) -> None:
    """Append each worker's temp PGN file into output_path, in worker order, then delete it.

    Worker chunks are contiguous slices of the (chronologically ordered) game list, so
    concatenating temp files in worker order reproduces the same order a sequential run
    would have produced. Uses the same blank-line-separator convention as store.save_game.
    """
    for tp in temp_paths:
        if not tp.exists():
            continue
        if tp.stat().st_size == 0:
            tp.unlink()
            continue

        content = tp.read_text(encoding="utf-8")
        existing = output_path.exists() and output_path.stat().st_size > 0
        with output_path.open("a", encoding="utf-8") as f:
            if existing:
                f.write("\n\n")
            f.write(content.strip())
            f.write("\n")
        tp.unlink()
        print(f"Merged {tp.name} into {output_path.name}")


def _run_parallel(to_process: List[Dict[str, Any]], args: argparse.Namespace, config: Dict[str, Any]) -> Tuple[int, int]:
    output_path = Path(args.output)

    n = min(args.workers, len(to_process))
    chunk_size = -(-len(to_process) // n)  # ceil division
    chunks = [to_process[i * chunk_size : (i + 1) * chunk_size] for i in range(n)]
    chunks = [c for c in chunks if c]

    temp_paths = [output_path.parent / f"{output_path.stem}.worker{i}{output_path.suffix}" for i in range(len(chunks))]

    result_queue: "mp.Queue" = mp.Queue()
    processes = [
        mp.Process(
            target=_worker_main,
            args=(
                i,
                chunk,
                args.stockfish,
                args.threads,
                args.depth,
                args.movetime,
                args.analysis_timeout,
                str(temp_paths[i]),
                config,
                result_queue,
            ),
        )
        for i, chunk in enumerate(chunks)
    ]

    print(f"Starting {len(processes)} worker process(es), {[len(c) for c in chunks]} game(s) each...")
    for p in processes:
        p.start()

    # Drain result_queue BEFORE join()ing: a worker's queue.put() runs on a background
    # feeder thread that writes to a pipe with limited OS buffer capacity, and the
    # worker process can't fully exit until that write completes. Calling join() first
    # (waiting for exit) while nothing is reading the pipe is a classic multiprocessing
    # deadlock -- see the "Joining processes that use queues" warning in the stdlib docs.
    stats: Dict[int, Tuple[int, int]] = {}
    try:
        while len(stats) < len(processes):
            worker_id, analyzed, failed = result_queue.get()
            stats[worker_id] = (analyzed, failed)
        for p in processes:
            p.join()
    except KeyboardInterrupt:
        print("\nInterrupted -- terminating workers...")
        for p in processes:
            p.terminate()
        for p in processes:
            p.join()
        raise
    finally:
        _merge_worker_files(temp_paths, output_path)

    analyzed = sum(a for a, _f in stats.values())
    failed = sum(f for _a, f in stats.values())
    return analyzed, failed


def main() -> None:
    args = parse_args()

    cara.ensure_cara_on_path()
    from app.services.online_import_service import OnlineImportService

    config = cara.load_config()

    if not Path(args.stockfish).exists():
        print(f"ERROR: Stockfish binary not found at {args.stockfish}", file=sys.stderr)
        sys.exit(1)

    output_path = Path(args.output)
    existing_links, latest_date = scan_existing(output_path)
    if not args.skip_existing:
        existing_links = set()
    elif existing_links:
        print(f"{len(existing_links)} already-analyzed game(s) found in {output_path}; duplicates will be skipped.")

    since_date = None
    if args.since_latest and latest_date:
        try:
            since_date = datetime.datetime.strptime(latest_date, "%Y.%m.%d")
            print(f"--since-latest: fetching from {latest_date} onward (newest game already analyzed).")
        except ValueError:
            print(f"--since-latest: unparseable newest Date {latest_date!r}, fetching everything.", file=sys.stderr)

    print(f"Fetching Chess.com games for '{args.username}'...")
    ok, message, pgn_list = OnlineImportService.import_chesscom_games(
        args.username, max_games=None, since_date=since_date
    )
    print(f"  Chess.com API: {message}")
    if not ok:
        print(f"ERROR: could not fetch games for '{args.username}': {message}", file=sys.stderr)
        sys.exit(1)
    if not pgn_list:
        print(f"No games found for '{args.username}'.", file=sys.stderr)
        sys.exit(1)

    print(f"Fetched {len(pgn_list)} game(s) (chronological, oldest first).")

    if args.limit is not None:
        pgn_list = pgn_list[-args.limit :]
        print(f"--limit {args.limit}: keeping the {len(pgn_list)} most recent game(s).")

    to_process, skip_count, parse_fail_count = _classify_games(pgn_list, existing_links, args.skip_existing)

    overall_start = time.time()
    if not to_process:
        analyzed, run_fail_count = 0, 0
    elif args.workers > 1:
        analyzed, run_fail_count = _run_parallel(to_process, args, config)
    else:
        analyzed, run_fail_count = _run_sequential(to_process, args, config)
    total_elapsed = time.time() - overall_start

    failed = parse_fail_count + run_fail_count
    print(
        f"\nDone in {total_elapsed:.1f}s. Analyzed {analyzed}, skipped {skip_count}, failed {failed} "
        f"(of {len(pgn_list)} considered). Output: {output_path}"
    )


if __name__ == "__main__":
    main()
