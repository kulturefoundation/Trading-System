import sqlite3
import time
import json
import hashlib
from datetime import datetime, timezone


class EventJournal:
    def __init__(self, db_path="journal.db"):
        self.db_path = db_path
        self.conn = sqlite3.connect(self.db_path)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.create_tables()

    def create_tables(self):
        cursor = self.conn.cursor()
        
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS event_journal (
            seq            INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id       TEXT NOT NULL UNIQUE,
            event_type     TEXT NOT NULL,
            priority       TEXT NOT NULL,
            symbol         TEXT,
            source         TEXT NOT NULL,
            event_time_utc TEXT NOT NULL,
            received_utc   TEXT NOT NULL,
            schema_version TEXT NOT NULL,
            payload_json   TEXT NOT NULL,
            payload_hash   TEXT NOT NULL,
            prev_hash      TEXT NOT NULL
        )
        """)
        
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS event_status (
            status_id   INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id    TEXT NOT NULL,
            consumer    TEXT NOT NULL,
            state       TEXT NOT NULL,
            ts_utc      TEXT NOT NULL
        )
        """)
        
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS dedupe_counter (
            counter_id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id   TEXT NOT NULL,
            ts_utc     TEXT NOT NULL
        )
        """)
        
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_journal_lookup
        ON event_journal (symbol, event_type, event_time_utc)
        """)
        
        cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS prevent_journal_update
        BEFORE UPDATE ON event_journal
        BEGIN
            SELECT RAISE(ABORT, 'Updates to event_journal are forbidden.');
        END;
        """)
        
        cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS prevent_journal_delete
        BEFORE DELETE ON event_journal
        BEGIN
            SELECT RAISE(ABORT, 'Deletes from event_journal are forbidden.');
        END;
        """)
        
        self.conn.commit()

    def canonical_json(self, payload):
        return json.dumps(payload, sort_keys=True, separators=(',', ':'),
                          allow_nan=False, ensure_ascii=False)

    def compute_hash(self, data):
        return hashlib.sha256(data.encode('utf-8')).hexdigest()

    def compute_event_id(self, source, event_type, symbol, event_time_utc, payload_hash):
        seed = f"{source}|{event_type}|{symbol}|{event_time_utc}|{payload_hash}"
        return self.compute_hash(seed)

    def write_event(self, event_type, priority, symbol, source, event_time_utc, payload):
        cursor = self.conn.cursor()
        payload_json = self.canonical_json(payload)
        payload_hash = self.compute_hash(payload_json)
        event_id = self.compute_event_id(source, event_type, symbol, event_time_utc, payload_hash)
        
        cursor.execute("SELECT payload_hash FROM event_journal ORDER BY seq DESC LIMIT 1")
        row = cursor.fetchone()
        prev_hash = row[0] if row else "GENESIS"
        
        cursor.execute("SELECT payload_hash FROM event_journal WHERE event_id = ?", (event_id,))
        existing = cursor.fetchone()
        
        if existing:
            if existing[0] == payload_hash:
                cursor.execute(
                    "INSERT INTO dedupe_counter (event_id, ts_utc) VALUES (?, ?)",
                    (event_id, datetime.now(timezone.utc).isoformat())
                )
                self.conn.commit()
                return (event_id, "DUPLICATE_IGNORED")
            else:
                self.conn.commit()
                return (event_id, "CONFLICT_ALERT")
        
        received_utc = datetime.now(timezone.utc).isoformat()
        cursor.execute("""
        INSERT INTO event_journal 
        (event_id, event_type, priority, symbol, source, event_time_utc, received_utc,
         schema_version, payload_json, payload_hash, prev_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (event_id, event_type, priority, symbol, source, event_time_utc,
              received_utc, "1.0", payload_json, payload_hash, prev_hash))
        
        self.conn.commit()
        return (event_id, "WRITTEN")

    def verify_chain(self):
        cursor = self.conn.cursor()
        cursor.execute("SELECT seq, event_id, payload_hash, prev_hash FROM event_journal ORDER BY seq ASC")
        rows = cursor.fetchall()
        if not rows:
            return (True, "Empty journal")
        expected_prev = "GENESIS"
        for seq, event_id, payload_hash, prev_hash in rows:
            if prev_hash != expected_prev:
                return (False, f"Chain broken at seq={seq}")
            expected_prev = payload_hash
        return (True, f"Chain valid for {len(rows)} events")

    def log_status(self, event_id, consumer, state):
        cursor = self.conn.cursor()
        cursor.execute(
            "INSERT INTO event_status (event_id, consumer, state, ts_utc) VALUES (?, ?, ?, ?)",
            (event_id, consumer, state, datetime.now(timezone.utc).isoformat())
        )
        self.conn.commit()

    def close(self):
        self.conn.close()
