import sqlite3
import time
from datetime import datetime, timezone

def create_run_ledger(db_path="test_desk.db"):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS baseline_runs (
        run_id INTEGER PRIMARY KEY AUTOINCREMENT,
        config_id TEXT NOT NULL,
        config_hash TEXT,
        feature_set_ver TEXT NOT NULL,
        window_start_utc TEXT,
        window_end_utc TEXT,
        status TEXT NOT NULL,
        invalid_reason TEXT,
        created_at_utc TEXT NOT NULL
    )
    """)
    conn.commit()
    conn.close()

create_run_ledger()
print("Run ledger ready")
