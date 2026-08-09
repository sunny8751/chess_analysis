#!/usr/bin/env python3
"""Spike: prove which CARA modules import headlessly (no QApplication, no display)."""
import sys
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "vendor" / "CARA"))

MODULES_TO_TRY = [
    "app.services.pgn_service",
    "app.services.uci_communication_service",
    "app.services.opening_service",
    "app.services.opening_encyclopedia_service",
    "app.services.game_summary_service",
    "app.services.player_stats_service",
    "app.services.move_analysis_service",
    "app.services.ai_service",
    "app.services.ai_model_discovery_service",
    "app.services.game_highlights.highlight_detector",
    "app.services.analysis_data_storage_service",
    "app.services.online_import_service",
    "app.services.error_pattern_service",
    "app.services.book_move_service",
    "app.services.brilliant_move_detection_service",
    "app.services.pv_plan_parser_service",
    "app.services.positional_heatmap.heatmap_calculator" if False else "app.services.positional_heatmap",
    "app.models.moveslist_model",
    "app.models.move_classification_model",
    "app.models.database_model",
    "app.models.metadata_model",
]

ok, fail = [], []
for mod in MODULES_TO_TRY:
    try:
        __import__(mod)
        ok.append(mod)
    except Exception as e:
        fail.append((mod, f"{type(e).__name__}: {e}"))

print(f"=== OK ({len(ok)}) ===")
for m in ok:
    print(" ", m)
print(f"\n=== FAIL ({len(fail)}) ===")
for m, err in fail:
    print(" ", m, "->", err)
