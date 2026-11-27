import unittest
import os
import json
from datetime import datetime, timezone
from engine.journal import EventJournal
from engine.features import FeatureBuilder

class TestFeatureBuilder(unittest.TestCase):
    TEST_JOURNAL_DB = "test_features_journal.db"
    
    def setUp(self):
        if os.path.exists(self.TEST_JOURNAL_DB):
            os.remove(self.TEST_JOURNAL_DB)
        self.journal = EventJournal(self.TEST_JOURNAL_DB)
        self.fb = FeatureBuilder(self.journal)
        
    def tearDown(self):
        self.journal.close()
        if os.path.exists(self.TEST_JOURNAL_DB):
            os.remove(self.TEST_JOURNAL_DB)
    
    def _add_bars(self, n=30, base_price=74000):
        """Helper: add N bar-close events."""
        for i in range(n):
            self.journal.write_event(
                "BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
                f"2026-11-12T{14 + (i // 60):02d}:{i % 60:02d}:00Z",
                {
                    "open": base_price + i,
                    "high": base_price + i + 50,
                    "low": base_price + i - 50,
                    "close": base_price + i + 10,
                    "volume": 100 + i
                }
            )
    
    def _add_funding(self, n=200, base_rate=0.0001):
        """Helper: add N funding events."""
        for i in range(n):
            self.journal.write_event(
                "FUNDING", "MEDIUM", "BTCUSDT", "binance",
                f"2026-10-01T{i % 24:02d}:00:00Z",
                {"funding_rate": base_rate + (i * 0.000001)}
            )
    
    # Test 1: Late arrival - event with early event_time but late seq must be excluded
    def test_late_arrival_excluded(self):
        # Write 30 bars
        self._add_bars(30)
        # Capture cutoff
        cutoff = self.journal.conn.execute("SELECT MAX(seq) FROM event_journal").fetchone()[0]
        
        # Now add a late-arriving event (later seq, but early event_time)
        self.journal.write_event(
            "BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            "2026-11-12T13:00:00Z",  # Early time
            {"open": 100, "high": 100, "low": 100, "close": 100, "volume": 0}
        )
        
        # Snapshot up to cutoff should NOT include the late event
        features = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:29:00Z")
        close = features["close"]["value"]
        
        # Should be from the 30th bar (~74039), not the late bar (100)
        self.assertGreater(close, 74000, "Late event should be excluded")
    
    # Test 2: Rebuild reproducibility - same features hash on rebuild
    def test_rebuild_reproducible(self):
        self._add_bars(30)
        self._add_funding(200)
        cutoff = self.journal.conn.execute("SELECT MAX(seq) FROM event_journal").fetchone()[0]
        
        features1 = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:29:00Z")
        hash1 = self.fb.compute_features_hash(features1)
        
        features2 = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:29:00Z")
        hash2 = self.fb.compute_features_hash(features2)
        
        self.assertEqual(hash1, hash2, "Rebuild should produce identical hash")
    
    # Test 3: Future-event immunity - adding later events doesn't change past snapshot
    def test_future_event_immunity(self):
        self._add_bars(30)
        cutoff = self.journal.conn.execute("SELECT MAX(seq) FROM event_journal").fetchone()[0]
        
        features1 = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:29:00Z")
        hash1 = self.fb.compute_features_hash(features1)
        
        # Add more events after the cutoff
        self._add_bars(30)
        
        # Rebuild with same cutoff
        features2 = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:29:00Z")
        hash2 = self.fb.compute_features_hash(features2)
        
        self.assertEqual(hash1, hash2, "Future events should not affect past snapshot")
    
    # Test 4: Window boundaries - insufficient bars returns invalid
    def test_insufficient_bars(self):
        self._add_bars(10)  # Less than 21 for EMA
        cutoff = self.journal.conn.execute("SELECT MAX(seq) FROM event_journal").fetchone()[0]
        
        features = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:09:00Z")
        
        self.assertFalse(features["ema_21"]["valid"])
        self.assertIn("insufficient", features["ema_21"]["reason"])
    
    # Test 5: Backfill gating - insufficient funding returns invalid
    def test_insufficient_funding(self):
        self._add_bars(30)
        self._add_funding(50)  # Less than 180
        cutoff = self.journal.conn.execute("SELECT MAX(seq) FROM event_journal").fetchone()[0]
        
        features = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:29:00Z")
        
        self.assertFalse(features["funding_percentile"]["valid"])
        self.assertIn("insufficient", features["funding_percentile"]["reason"])
    
    # Test 6: Equal timestamps - deterministic ordering via seq
    def test_equal_timestamps(self):
        # Two events with same event_time
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
                                  "2026-11-12T14:00:00Z", {"open": 1, "high": 2, "low": 1, "close": 2, "volume": 1})
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
                                  "2026-11-12T14:00:00Z", {"open": 2, "high": 3, "low": 2, "close": 3, "volume": 2})
        
        cutoff = self.journal.conn.execute("SELECT MAX(seq) FROM event_journal").fetchone()[0]
        features = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:00:00Z")
        
        # Last bar written should be the last one read (seq order)
        self.assertEqual(features["close"]["value"], 3)
    
    # Test 7: Degenerate inputs - MAD=0 case (constant series)
    def test_constant_series(self):
        # All bars identical - ATR should be 0
        for i in range(30):
            self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
                f"2026-11-12T14:{i:02d}:00Z",
                {"open": 100, "high": 100, "low": 100, "close": 100, "volume": 1})
        
        cutoff = self.journal.conn.execute("SELECT MAX(seq) FROM event_journal").fetchone()[0]
        features = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:29:00Z")
        
        self.assertEqual(features["atr_14"]["value"], 0.0)
        self.assertTrue(features["atr_14"]["valid"])
    
    # Test 8: Hash stability
    def test_hash_stability(self):
        self._add_bars(30)
        self._add_funding(200)
        cutoff = self.journal.conn.execute("SELECT MAX(seq) FROM event_journal").fetchone()[0]
        
        features = self.fb.build_snapshot("BTCUSDT", cutoff, "2026-11-12T14:29:00Z")
        hash1 = self.fb.compute_features_hash(features)
        hash2 = self.fb.compute_features_hash(features)
        
        self.assertEqual(hash1, hash2)
        self.assertEqual(len(hash1), 64)  # SHA256 hex

if __name__ == '__main__':
    unittest.main()
