"""Bootstrap helpers for importing and using vendored CARA (pguntermann/CARA) code.

CARA (vendor/CARA) is a PyQt6 desktop app, but its app/services and app/models
layer is almost entirely plain Python. This module puts vendor/CARA on
sys.path so `import app.services...` / `import app.models...` resolve to
CARA's code, and loads CARA's real app/config/config.json the same way CARA
itself does (via app.config.config_loader.ConfigLoader).

IMPORTANT NAMING NOTE: this package is named `chess_core`, not `chess`,
specifically to avoid shadowing the `python-chess` library (imported as
`import chess` / `import chess.pgn` throughout vendor/CARA). We verified
empirically that a same-named top-level package earlier on sys.path *does*
shadow a same-named third-party package, which would silently break every
`import chess` inside vendor/CARA.
"""

from __future__ import annotations

import copy
import sys
import types
from pathlib import Path
from typing import Any, Dict, Optional

from . import qt_free_models

REPO_ROOT = Path(__file__).resolve().parent.parent
CARA_ROOT = REPO_ROOT / "vendor" / "CARA"

_cara_on_path = False
_config_cache: Optional[Dict[str, Any]] = None

# app.models.{moveslist_model,database_model,move_classification_model} each
# define a plain data class (or, for move_classification_model, a settings
# holder) in the same file as a QAbstractTableModel/QObject subclass, so
# importing the real file at all -- for anything -- requires PyQt6. Nothing
# chess_core/chess_web touches ever needs the Qt widget classes those files
# also define, only these plain classes, which CARA's own service layer
# (GameSummaryService, AnalysisDataStorageService, ...) also imports by the
# same names. See qt_free_models.py for why and what's ported.
_QT_FREE_MODEL_SHIMS = {
    "app.models.moveslist_model": ("MoveData",),
    "app.models.database_model": ("GameData",),
    "app.models.move_classification_model": ("MoveClassificationModel",),
}


def _install_qt_free_model_shims() -> None:
    """Pre-register Qt-free stand-ins in sys.modules for CARA's Qt-tangled
    model files, so every `from app.models.X import Y` (ours and CARA's own)
    picks these up instead of ever importing the real, PyQt6-requiring file.
    """
    for mod_name, attrs in _QT_FREE_MODEL_SHIMS.items():
        if mod_name in sys.modules:
            continue
        shim = types.ModuleType(mod_name)
        for attr in attrs:
            setattr(shim, attr, getattr(qt_free_models, attr))
        sys.modules[mod_name] = shim


def ensure_cara_on_path() -> None:
    """Put vendor/CARA on sys.path (idempotent) so `import app.*` resolves to CARA."""
    global _cara_on_path
    if _cara_on_path:
        return
    if not CARA_ROOT.exists():
        raise FileNotFoundError(
            f"vendor/CARA not found at {CARA_ROOT}. Did you `git submodule update --init`?"
        )
    cara_str = str(CARA_ROOT)
    if cara_str not in sys.path:
        # Insert (not append) so CARA's own `app` package wins over any
        # same-named package that might otherwise be found later on the path.
        sys.path.insert(0, cara_str)
    _install_qt_free_model_shims()
    _cara_on_path = True


def load_config(*, disable_file_logging: bool = True) -> Dict[str, Any]:
    """Load CARA's real app/config/config.json the way CARA itself does.

    Uses app.config.config_loader.ConfigLoader().load(), which loads
    config.json, merges the default style config, expands $ref placeholders,
    and validates required keys -- exactly what CARA's MainWindow does at
    startup. Result is cached (ConfigLoader has no external side effects).

    By default we also flip `logging.file.enabled` off and initialize
    CARA's LoggingService singleton with that tweaked config *before* any
    other CARA module gets a chance to lazily initialize it with the
    unmodified config. This is a deliberate, narrow deviation from "load it
    exactly like CARA": CARA's LoggingService writes cara.log next to
    vendor/CARA (portable-mode data dir resolution), which would dirty the
    vendored submodule's working tree on every run. Nothing about
    GameSummaryService / MoveAnalysisService / etc. reads the logging
    section, so this has no effect on analysis results.
    """
    global _config_cache
    if _config_cache is not None:
        return _config_cache

    ensure_cara_on_path()
    from app.config.config_loader import ConfigLoader

    config = ConfigLoader().load()

    if disable_file_logging:
        try:
            from app.services.logging_service import LoggingService

            logging_config = copy.deepcopy(config)
            logging_config.setdefault("logging", {}).setdefault("file", {})["enabled"] = False
            LoggingService.get_instance(logging_config)
        except Exception:
            # Best-effort only; if this fails, CARA just logs errors to
            # vendor/CARA/cara.log as it normally would.
            pass

    _config_cache = config
    return config


def stockfish_default_path() -> Path:
    """Best-effort default Stockfish path for this machine."""
    return Path("/usr/local/bin/stockfish")
