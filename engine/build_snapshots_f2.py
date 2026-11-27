"""
Rebuild decision_snapshots with feature_set_ver='f2' (adds ema_9).
Preserves f1 snapshots for audit.
"""
import sqlite3
import json
import hashlib
import os
from datetime import datetime, timezone
from engine.journal import EventJournal
from engine.features import FeatureBuilder
from engine.database import TradingDatabase


def build_f2_snapshots(symbol="BTCUSDT"):
    journal = EventJournal("journal.db")
    db = TradingDatabase("test_desk.db")
    
    # f2 table (or reuse decision_snapshots with feature_set_ver column)
    cursor = db.conn.cursor()
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS decision_snapshots (
        snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol TEXT NOT NULL,
        as_of_utc TEXT NOT NULL,
        journal_seq_cutoff INTEGER NOT NULL,
        knowledge_mode TEXT NOT NULL DEFAULT 'RESEARCH_BACKFILL',
        provenance TEXT NOT NULL DEFAULT 'backfill',
        feature_set_ver TEXT NOT NULL DEFAULT 'f1',
        features_json TEXT NOT NULL,
        features_hash TEXT NOT NULL,
        created_at_utc TEXT NOT NULL,
        UNIQUE(symbol, as_of_utc, journal_seq_cutoff, feature_set_ver)
    )
    """)
    db.conn.commit()
    
    # Get all BAR_CLOSE events
    j_cursor = journal.conn.cursor()
    j_cursor.execute("""
        SELECT seq, event_time_utc FROM event_journal
        WHERE symbol = ? AND event_type = 'BAR_CLOSE'
        ORDER BY seq ASC
    """, (symbol,))
    bars = j_cursor.fetchall()
    
    print(f"Rebuilding {len(bars)} snapshots as f2...")
    
    fb = FeatureBuilder(journal)
    written = 0
    skipped = 0
    
    for i, (seq, event_time) in enumerate(bars):
        try:
            features = fb.build_snapshot(symbol, seq_cutoff=seq, bar_close_utc=event_time)
            features_json = json.dumps(features, sort_keys=True, separators=(',', ':'), allow_nan=False)
            features_hash = hashlib.sha256(features_json.encode()).hexdigest()
            
            cursor.execute("""
            INSERT OR IGNORE INTO decision_snapshots
            (symbol, as_of_utc, journal_seq_cutoff, knowledge_mode, provenance,
             feature_set_ver, features_json, features_hash, created_at_utc)
            VALUES (?, ?, ?, 'RESEARCH_BACKFILL', 'backfill', 'f2', ?, ?, ?)
            """, (symbol, event_time, seq, features_json, features_hash,
                  datetime.now(timezone.utc).isoformat()))
            
            if cursor.rowcount > 0:
                written += 1
            else:
                skipped += 1
        except Exception as e:
            print(f"Error at seq={seq}: {e}")
            skipped += 1
        
        if (i + 1) % 5000 == 0:
            db.conn.commit()
            print(f"  {i+1}/{len(bars)} | written={written}, skipped={skipped}")
    
    db.conn.commit()
    
    # Verify count
    cursor.execute("SELECT COUNT(*) FROM decision_snapshots WHERE feature_set_ver='f2'")
    count = cursor.fetchone()[0]
    print(f"\nf2 snapshots: {count}")
    print(f"Written this run: {written}")
    print(f"Skipped (already exist): {skipped}")
    
    journal.close()
    db.conn.close()


if __name__ == "__main__":
    build_f2_snapshots("BTCUSDT")
