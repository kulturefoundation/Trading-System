import sqlite3
from datetime import datetime, timezone

conn = sqlite3.connect("test_desk.db")
cursor = conn.cursor()

# Log the broken f1 run
cursor.execute("""
INSERT INTO baseline_runs 
(config_id, config_hash, feature_set_ver, window_start_utc, window_end_utc, status, invalid_reason, created_at_utc)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
""", (
    "ema_9_21_long_short",
    "N/A",
    "f1",
    "2022-11-14T00:00:00+00:00",
    "2025-11-01T00:00:00+00:00",
    "INVALID",
    "required feature ema_9 absent from f1 (only ema_21 present, all decisions returned WAIT)",
    datetime.now(timezone.utc).isoformat(),
))
conn.commit()
print(f"Logged f1 broken run as INVALID. Total runs: {cursor.execute('SELECT COUNT(*) FROM baseline_runs').fetchone()[0]}")
conn.close()
