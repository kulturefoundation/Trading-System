"""
Snapshot Builder: iterates journal BAR_CLOSE events, computes features,
writes to decision_snapshots in test_desk.db.
"""
import sqlite3
import json
import hashlib
import os
import time
from datetime import datetime, timezone
from engine.journal import EventJournal
from engine.features import FeatureBuilder


def create_snapshots_table(db):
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
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_snapshots_symbol_seq 
    ON decision_snapshots (symbol, journal_seq_cutoff)
    """)
    # Immutability
    cursor.execute("""
    CREATE TRIGGER IF NOT EXISTS prevent_snapshot_update
    BEFORE UPDATE ON decision_snapshots
    BEGIN
        SELECT RAISE(ABORT, 'Updates to decision_snapshots forbidden.');
    END;
    """)
    db.conn.commit()


def build_all_snapshots(symbol="BTCUSDT"):
    from engine.database import TradingDatabase
    journal = EventJournal("journal.db")
    db = TradingDatabase("test_desk.db")
    
    create_snapshots_table(db)
    
    cursor = journal.conn.cursor()
    cursor.execute("""
        SELECT seq, event_time_utc, payload_json 
        FROM event_journal 
        WHERE symbol = ? AND event_type = 'BAR_CLOSE'
        ORDER BY seq ASC
    """, (symbol,))
    bars = cursor.fetchall()
    
    print(f"Building snapshots for {len(bars)} bars...")
    
    fb = FeatureBuilder(journal)
    db_cursor = db.conn.cursor()
    
    written = 0
    skipped = 0
    batch_size = 500
    
    # Pre-compute all snapshots to avoid repeated transaction overhead
    for i, (seq, event_time, payload_json) in enumerate(bars):
        try:
            features = fb.build_snapshot(symbol, seq_cutoff=seq, bar_close_utc=event_time)
            features_json = json.dumps(features, sort_keys=True, separators=(',', ':'), allow_nan=False)
            features_hash = hashlib.sha256(features_json.encode('utf-8')).hexdigest()
            
            db_cursor.execute("""
                INSERT OR IGNORE INTO decision_snapshots
                (symbol, as_of_utc, journal_seq_cutoff, knowledge_mode, provenance,
                 feature_set_ver, features_json, features_hash, created_at_utc)
                VALUES (?, ?, ?, 'RESEARCH_BACKFILL', 'backfill', 'f1', ?, ?, ?)
            """, (symbol, event_time, seq, features_json, features_hash,
                  datetime.now(timezone.utc).isoformat()))
            
            if db_cursor.rowcount > 0:
                written += 1
            else:
                skipped += 1
        except Exception as e:
            print(f"Error at seq={seq}: {e}")
            skipped += 1
        
        if (i + 1) % batch_size == 0:
            db.conn.commit()
            print(f"  Progress: {i+1}/{len(bars)} | written={written}, skipped={skipped}")
    
    db.conn.commit()
    print(f"\nSnapshot build complete.")
    print(f"  Written: {written}")
    print(f"  Skipped: {skipped}")
    journal.close()
    db.conn.close()


def verify_snapshot_sample(symbol="BTCUSDT", n=20):
    """Rebuild a sample of snapshots and verify hashes match."""
    from engine.database import TradingDatabase
    journal = EventJournal("journal.db")
    db = TradingDatabase("test_desk.db")
    
    fb = FeatureBuilder(journal)
    db_cursor = db.conn.cursor()
    
    db_cursor.execute("""
        SELECT snapshot_id, journal_seq_cutoff, as_of_utc, features_json, features_hash
        FROM decision_snapshots
        WHERE symbol = ?
        ORDER BY RANDOM() LIMIT ?
    """, (symbol, n))
    
    matches = 0
    mismatches = 0
    for snapshot_id, seq, as_of, stored_json, stored_hash in db_cursor.fetchall():
        features = fb.build_snapshot(symbol, seq_cutoff=seq, bar_close_utc=as_of)
        rebuilt_json = json.dumps(features, sort_keys=True, separators=(',', ':'), allow_nan=False)
        rebuilt_hash = hashlib.sha256(rebuilt_json.encode('utf-8')).hexdigest()
        if rebuilt_hash == stored_hash:
            matches += 1
        else:
            mismatches += 1
            print(f"MISMATCH at snapshot_id={snapshot_id}: {rebuilt_hash[:8]} != {stored_hash[:8]}")
    
    print(f"\nVerification sample of {n}:")
    print(f"  Matches: {matches}")
    print(f"  Mismatches: {mismatches}")
    journal.close()
    db.conn.close()
    return matches, mismatches


if __name__ == "__main__":
    build_all_snapshots("BTCUSDT")
    verify_snapshot_sample("BTCUSDT", n=20)
