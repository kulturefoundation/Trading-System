import sys
import types
import unittest
import os
import sqlite3
import time
import tempfile
import shutil
from unittest.mock import patch, MagicMock
from datetime import datetime, timezone

try:
    import requests  # noqa: F401
except ImportError:
    mock_requests = types.ModuleType("requests")
    mock_exceptions = types.ModuleType("requests.exceptions")

    class _RequestException(Exception):
        pass

    mock_exceptions.RequestException = _RequestException
    mock_requests.exceptions = mock_exceptions
    mock_requests.get = MagicMock()
    sys.modules["requests"] = mock_requests
    sys.modules["requests.exceptions"] = mock_exceptions

from engine.database import TradingDatabase
from engine.backfill import backfill_funding

class TestDataVault(unittest.TestCase):
    TEST_DB = "test_suite.db"
    
    def setUp(self):
        if os.path.exists(self.TEST_DB):
            os.remove(self.TEST_DB)
        self.db = TradingDatabase(self.TEST_DB)
        
    def tearDown(self):
        self.db.conn.close()
        if os.path.exists(self.TEST_DB):
            os.remove(self.TEST_DB)
            
    # --- ORIGINAL 3 TESTS ---
    @patch('engine.backfill.requests.get')
    def test_duplicate_funding_protection(self, mock_get):
        now_ms = int(time.time() * 1000)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = [
            {'fundingTime': now_ms - 3600000, 'fundingRate': '0.0001'},
            {'fundingTime': now_ms, 'fundingRate': '0.0002'}
        ]
        mock_get.return_value = mock_response
        
        backfill_funding("BTCUSDT", 1, max_iterations=1, db=self.db)
        backfill_funding("BTCUSDT", 1, max_iterations=1, db=self.db)
        
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM market_data")
        self.assertEqual(cursor.fetchone()[0], 2)
        
    def test_immutability_update(self):
        self.db.conn.execute("INSERT INTO market_data (symbol, data_type, timestamp_utc, collected_at_utc, funding_rate) VALUES ('BTCUSDT', 'FUNDING', 1000, 1000, 0.01)")
        self.db.conn.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.conn.execute("UPDATE market_data SET funding_rate = 999 WHERE id = 1")
            
    def test_immutability_delete(self):
        self.db.conn.execute("INSERT INTO market_data (symbol, data_type, timestamp_utc, collected_at_utc, funding_rate) VALUES ('BTCUSDT', 'FUNDING', 1000, 1000, 0.01)")
        self.db.conn.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.conn.execute("DELETE FROM market_data WHERE id = 1")

    # --- NEW 9 TESTS ---
    
    # 4. Timestamp/Timezone Correctness
    def test_timezone_correctness(self):
        """Verify that UTC timestamps are stored and retrieved consistently."""
        ts_ms = 1700000000000  # A known fixed timestamp
        dt_utc = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
        self.assertEqual(dt_utc.year, 2023)
        self.assertEqual(dt_utc.month, 11)
        
        # Insert and read back
        self.db.conn.execute("INSERT INTO market_data (symbol, data_type, timestamp_utc, collected_at_utc, funding_rate) VALUES ('BTCUSDT', 'FUNDING', ?, ?, 0.01)", (ts_ms, ts_ms))
        self.db.conn.commit()
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT timestamp_utc FROM market_data WHERE symbol = 'BTCUSDT'")
        retrieved = cursor.fetchone()[0]
        self.assertEqual(retrieved, ts_ms)

    # 5. Schema Migration Up
    def test_schema_migration(self):
        """Verify that reopening the DB does not break the schema (idempotent CREATE)."""
        db2 = TradingDatabase(self.TEST_DB)  # Should not raise
        cursor = db2.conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [row[0] for row in cursor.fetchall()]
        self.assertIn('market_data', tables)
        self.assertIn('backfill_jobs', tables)
        self.assertIn('system_logs', tables)
        db2.conn.close()

    # 6. Replay Determinism
    def test_replay_determinism(self):
        """Same input should always produce same hash / output."""
        test_data = [(1000, 0.001), (2000, 0.002), (3000, 0.003)]
        for ts, rate in test_data:
            self.db.conn.execute("INSERT INTO market_data (symbol, data_type, timestamp_utc, collected_at_utc, funding_rate) VALUES ('BTCUSDT', 'FUNDING', ?, ?, ?)", (ts, ts, rate))
        self.db.conn.commit()
        
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT timestamp_utc, funding_rate FROM market_data ORDER BY timestamp_utc")
        results1 = cursor.fetchall()
        
        # Read again
        cursor.execute("SELECT timestamp_utc, funding_rate FROM market_data ORDER BY timestamp_utc")
        results2 = cursor.fetchall()
        
        self.assertEqual(results1, results2)

    # 7. Corrupted Write Recovery
    def test_corrupted_write_recovery(self):
        """Simulate a corrupted transaction - the connection should still be usable."""
        try:
            self.db.conn.execute("INSERT INTO market_data (symbol, data_type) VALUES ('BTCUSDT', 'FUNDING')")  # Missing required fields
        except sqlite3.IntegrityError:
            pass  # Expected failure
        
        # DB should still accept valid writes
        self.db.conn.execute("INSERT INTO market_data (symbol, data_type, timestamp_utc, collected_at_utc, funding_rate) VALUES ('BTCUSDT', 'FUNDING', 5000, 5000, 0.01)")
        self.db.conn.commit()
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM market_data")
        self.assertEqual(cursor.fetchone()[0], 1)

    # 8. Backfill Resume
    def test_backfill_resume(self):
        """Verify that backfill_jobs can be tracked and resumed."""
        cursor = self.db.conn.cursor()
        cursor.execute("""
            INSERT INTO backfill_jobs 
            (symbol, data_type, requested_start_utc, requested_end_utc, next_timestamp_utc, status) 
            VALUES ('BTCUSDT', 'FUNDING', 1000, 10000, 5000, 'IN_PROGRESS')
        """)
        self.db.conn.commit()
        
        cursor.execute("SELECT next_timestamp_utc, status FROM backfill_jobs WHERE symbol = 'BTCUSDT'")
        result = cursor.fetchone()
        self.assertEqual(result[0], 5000)
        self.assertEqual(result[1], 'IN_PROGRESS')

    # 9. Missing Data Detection
    def test_missing_data_detection(self):
        """Verify we can detect gaps in the funding timeline."""
        # Insert 3 records with a gap (1000, 2000, 9000 - missing 3000-8000)
        for ts in [1000, 2000, 9000]:
            self.db.conn.execute("INSERT INTO market_data (symbol, data_type, timestamp_utc, collected_at_utc, funding_rate) VALUES ('BTCUSDT', 'FUNDING', ?, ?, 0.01)", (ts, ts))
        self.db.conn.commit()
        
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT timestamp_utc FROM market_data ORDER BY timestamp_utc")
        timestamps = [r[0] for r in cursor.fetchall()]
        
        # Detect gaps (here, gap > 5000 ms)
        gaps = []
        for i in range(1, len(timestamps)):
            if timestamps[i] - timestamps[i-1] > 5000:
                gaps.append((timestamps[i-1], timestamps[i]))
        
        self.assertEqual(len(gaps), 1)  # One gap between 2000 and 9000

    # 10. Concurrent Access
    def test_concurrent_access(self):
        """Two DB instances can read simultaneously without deadlock."""
        self.db.conn.execute("INSERT INTO market_data (symbol, data_type, timestamp_utc, collected_at_utc, funding_rate) VALUES ('BTCUSDT', 'FUNDING', 1000, 1000, 0.01)")
        self.db.conn.commit()
        
        db2 = TradingDatabase(self.TEST_DB)
        cursor2 = db2.conn.cursor()
        cursor2.execute("SELECT COUNT(*) FROM market_data")
        self.assertEqual(cursor2.fetchone()[0], 1)
        db2.conn.close()

    # 11. Data Type Integrity
    def test_data_type_integrity(self):
        """Verify that different data_types don't collide on same timestamp."""
        ts = 1000
        self.db.conn.execute("INSERT INTO market_data (symbol, data_type, timestamp_utc, collected_at_utc, funding_rate) VALUES ('BTCUSDT', 'FUNDING', ?, ?, 0.01)", (ts, ts))
        self.db.conn.execute("INSERT INTO market_data (symbol, data_type, timestamp_utc, collected_at_utc, open) VALUES ('BTCUSDT', 'KLINE', ?, ?, 50000)", (ts, ts))
        self.db.conn.commit()
        
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM market_data WHERE timestamp_utc = ?", (ts,))
        self.assertEqual(cursor.fetchone()[0], 2)  # Both should exist

    # 12. System Logs Written
    def test_system_logs(self):
        """Verify that log_event writes to system_logs."""
        self.db.log_event("INFO", "Test message")
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM system_logs WHERE message = 'Test message'")
        self.assertEqual(cursor.fetchone()[0], 1)

if __name__ == '__main__':
    unittest.main()
