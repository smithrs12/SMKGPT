import logging
import os
import sys
import time
import threading
from datetime import datetime, timezone

# --- Configurable defaults ---
_DEFAULT_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# --- Deduplicated log memory (thread-safe) ---
_log_cache = {}
_log_lock = threading.Lock()

def _level_from_env(name: str) -> int:
    return getattr(logging, name, logging.INFO)

def setup_logger(name: str = "BotLogger", level: str | int = _DEFAULT_LEVEL) -> logging.Logger:
    """
    Create a singleton-style logger:
    - No duplicate handlers if imported multiple times
    - UTC timestamps
    - Level controlled by LOG_LEVEL env (default INFO)
    """
    logger = logging.getLogger(name)

    # Accept string or int levels
    if isinstance(level, str):
        logger.setLevel(_level_from_env(level))
    else:
        logger.setLevel(level)

    # Avoid duplicate handlers if re-imported
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(logger.level)

        class UTCFormatter(logging.Formatter):
            converter = time.gmtime  # force UTC without touching records

        fmt = "%(asctime)sZ [%(levelname)s] %(name)s: %(message)s"
        datefmt = "%Y-%m-%dT%H:%M:%S"
        handler.setFormatter(UTCFormatter(fmt=fmt, datefmt=datefmt))

        logger.addHandler(handler)
        logger.propagate = False  # don't bubble to root (avoids Streamlit dupes)

    return logger

# --- Global logger instance ---
logger = setup_logger()

def set_level(level: str | int) -> None:
    """Dynamically change log level at runtime."""
    logger.setLevel(_level_from_env(level) if isinstance(level, str) else level)
    for h in logger.handlers:
        h.setLevel(logger.level)

def get_logger(child_name: str) -> logging.Logger:
    """Get a namespaced child logger (e.g., 'BotLogger.auth')."""
    return logger.getChild(child_name)

# --- Deduplicated Logging ---
def deduped_log(level: str, message: str, cooldown_sec: int = 60) -> None:
    """
    Log a message only if it hasn't been logged in the last cooldown window.
    Prevents flooding inside tight loops.
    """
    now = time.time()
    key = f"{level}:{message}"
    with _log_lock:
        last_time = _log_cache.get(key, 0.0)
        if now - last_time < cooldown_sec:
            return
        _log_cache[key] = now
    getattr(logger, level, logger.info)(message)

# --- Convenience aliases ---
def debug(msg: str) -> None: logger.debug(msg)
def info(msg: str) -> None: logger.info(msg)
def warning(msg: str) -> None: logger.warning(msg)  # preferred stdlib name
def error(msg: str) -> None: logger.error(msg)

# Backwards-compat alias if you already used `warn(...)` elsewhere
def warn(msg: str) -> None: logger.warning(msg)

# --- Optional metric helper ---
def log_metric(name: str, value, unit: str = "") -> None:
    logger.info(f"[METRIC] {name}: {value} {unit}")

# --- Back-compat: allow logger.deduped_log(...) calls ---
try:
    logger  # ensure the module-level logger exists
except NameError:
    import logging
    logger = logging.getLogger("BotLogger")

if not hasattr(logger, "deduped_log"):
    # attach the existing function as a method
    logger.deduped_log = deduped_log  # type: ignore[attr-defined]
