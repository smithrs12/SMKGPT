# common/db.py
import os
import sqlite3
from datetime import datetime

# Where to store the DB. You can override via env var.
DB_PATH = os.getenv("DB_PATH", "/app/data/trading_logs.db")

def _ensure_dir():
    d = os.path.dirname(DB_PATH)
    if d and not os.path.exists(d):
        os.makedirs(d, exist_ok=True)

def _connect():
    """
    Create a connection configured for container/threaded usage.
    """
    _ensure_dir()
    conn = sqlite3.connect(
        DB_PATH,
        detect_types=sqlite3.PARSE_DECLTYPES,
        check_same_thread=False,   # streamlit/worker threads
        timeout=10                 # avoid busy errors
    )
    # Better concurrent read/write behavior
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn

def init_db():
    with _connect() as conn:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS trade_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                ticker TEXT NOT NULL,
                action TEXT NOT NULL,
                confidence REAL,
                price REAL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS model_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                model_type TEXT NOT NULL,
                accuracy REAL,
                sample_count INTEGER
            )
        """)
        conn.commit()

def log_trade(ticker: str, action: str, confidence: float, price: float):
    try:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO trade_log (timestamp, ticker, action, confidence, price)
                VALUES (?, ?, ?, ?, ?)
                """,
                (datetime.utcnow().isoformat(), ticker, action, confidence, price)
            )
            conn.commit()
    except Exception as e:
        print(f"❌ log_trade failed: {e}")

def log_model(model_type: str, accuracy: float, sample_count: int):
    try:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO model_log (timestamp, model_type, accuracy, sample_count)
                VALUES (?, ?, ?, ?)
                """,
                (datetime.utcnow().isoformat(), model_type, accuracy, sample_count)
            )
            conn.commit()
    except Exception as e:
        print(f"❌ log_model failed: {e}")

def log_pnl(ticker: str, entry_price: float, exit_price: float, pnl: float, duration):
    # Still just prints (so we don’t change behavior). You can persist if you want.
    try:
        print(
            f"💰 PnL Log — {ticker}: "
            f"Entry=${entry_price:.2f}, Exit=${exit_price:.2f}, "
            f"PnL={pnl:.2%}, Duration={duration}"
        )
    except Exception as e:
        print(f"❌ Failed to log PnL for {ticker}: {e}")

# Auto-init on import (safe because we use IF NOT EXISTS)
try:
    init_db()
except Exception as _e:
    print(f"⚠️ init_db warning: {_e}")
