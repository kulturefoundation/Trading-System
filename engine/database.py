import sqlite3
import time

class TradingDatabase:
    def __init__(self, db_path="test_desk.db"):
        self.db_path = db_path
        self.conn = sqlite3.connect(self.db_path)
        self.create_tables()

    def create_tables(self):
        cursor = self.conn.cursor()
        
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS market_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            data_type TEXT NOT NULL,
            interval TEXT DEFAULT 'NA',
            timestamp_utc INTEGER NOT NULL,
            collected_at_utc INTEGER NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            funding_rate REAL, open_interest REAL,
            source_endpoint TEXT,
            collection_status TEXT DEFAULT 'VERIFIED',
            UNIQUE(symbol, data_type, interval, timestamp_utc)
        )
        """)
        
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS backfill_jobs (
            job_id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            data_type TEXT NOT NULL,
            requested_start_utc INTEGER NOT NULL,
            requested_end_utc INTEGER NOT NULL,
            next_timestamp_utc INTEGER NOT NULL,
            records_processed INTEGER DEFAULT 0,
            status TEXT DEFAULT 'IN_PROGRESS',
            last_error TEXT,
            started_at_utc INTEGER,
            updated_at_utc INTEGER
        )
        """)
        
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS system_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp_utc INTEGER NOT NULL,
            level TEXT NOT NULL,
            message TEXT NOT NULL
        )
        """)
        
        cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS prevent_market_data_update
        BEFORE UPDATE ON market_data
        BEGIN
            SELECT RAISE(ABORT, 'Updates to market_data are forbidden.');
        END;
        """)
        
        cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS prevent_market_data_delete
        BEFORE DELETE ON market_data
        BEGIN
            SELECT RAISE(ABORT, 'Deletes from market_data are forbidden.');
        END;
        """)
        
        self.conn.commit()
        
    def log_event(self, level, message):
        cursor = self.conn.cursor()
        cursor.execute("INSERT INTO system_logs (timestamp_utc, level, message) VALUES (?, ?, ?)", (int(time.time() * 1000), level, message))
        self.conn.commit()
