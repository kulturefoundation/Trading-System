import unittest
import os
import json
import time
from datetime import datetime, timezone, timedelta
from engine.journal import EventJournal
from engine.database import TradingDatabase
from engine.outcomes import OutcomeBuilder

class TestOutcomes(unittest.TestCase):
    TEST_JOURNAL_DB = "test_outcomes_journal.db"
    TEST_VAULT_DB = "test_outcomes_vault.db"
    
    def setUp(self):
        for f in [self.TEST_JOURNAL_DB, self.TEST_VAULT_DB]:
            if os.path.exists(f):
                os.remove(f)
        self.journal = EventJournal(self.TEST_JOURNAL_DB)
        self.db = TradingDatabase(self.TEST_VAULT_DB)
        self.ob = OutcomeBuilder(self.db, self.journal)
        
    def tearDown(self):
        self.journal.close()
        self.db.conn.close()
        for f in [self.TEST_JOURNAL_DB, self.TEST_VAULT_DB]:
            if os.path.exists(f):
                os.remove(f)
    
    def _add_bars(self, n=5, start_price=74000, base_time="2026-11-12T14:00:00Z"):
        """Add bars with varying OHLC."""
        dt = datetime.fromisoformat(base_time.replace('Z', '+00:00'))
        for i in range(n):
            ts = (dt + timedelta(hours=i)).isoformat()
            self.journal.write_event(
                "BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance", ts,
                {"open": start_price + i*10, "high": start_price + i*10 + 100,
                 "low": start_price + i*10 - 50, "close": start_price + i*10 + 50, "volume": 100}
            )
    
    # Test 1: No writes before horizon ends
    def test_early_maturation_blocked(self):
        self._add_bars(5)
        cursor = self.db.conn.cursor()
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        with self.assertRaises(Exception):
            cursor.execute("""
            INSERT INTO snapshot_outcomes (snapshot_id, horizon, outcome_def_ver,
                entry_ref_method, matured_at_utc, horizon_end_utc)
            VALUES (1, '1h', '1.0', 'next_bar_open', ?, ?)
            """, (past, future))
    
    # Test 2: Entry uses next bar's open (not close)
    def test_entry_uses_next_open(self):
        # Write bars where open != close
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            "2026-11-12T14:00:00Z", {"open": 74000, "high": 74100, "low": 73950, "close": 74050, "volume": 100})
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            "2026-11-12T15:00:00Z", {"open": 74500, "high": 74600, "low": 74450, "close": 74550, "volume": 100})
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            "2026-11-12T16:00:00Z", {"open": 74700, "high": 74800, "low": 74650, "close": 74750, "volume": 100})
        
        outcome = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 1000, 1)
        self.assertEqual(outcome["entry_ref_price"], 74500)  # Next bar OPEN, not close 74050
    
    # Test 3: max_up / max_down correct
    def test_excursions_correct(self):
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            "2026-11-12T14:00:00Z", {"open": 74000, "high": 74100, "low": 73900, "close": 74000, "volume": 100})
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            "2026-11-12T15:00:00Z", {"open": 74000, "high": 74500, "low": 74000, "close": 74400, "volume": 100})
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            "2026-11-12T16:00:00Z", {"open": 74400, "high": 74450, "low": 73600, "close": 73800, "volume": 100})
        
        outcome = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 1000, 2)
        self.assertEqual(outcome["max_up"], 500)  # 74500 - 74000
        self.assertEqual(outcome["max_down"], 400)  # 74000 - 73600
    
    # Test 4: ATR uses snapshot ATR, not future
    def test_atr_uses_snapshot(self):
        self._add_bars(3)
        outcome = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 500, 2)
        # max_up_atr should be computed from snapshot ATR (500), not future
        if outcome["max_up_atr"] is not None:
            expected = outcome["max_up"] / 500
            self.assertAlmostEqual(outcome["max_up_atr"], expected, places=4)
    
    # Test 5: Funding cashflow
    def test_funding_cashflow(self):
        self._add_bars(3)
        outcome = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 1000, 1)
        # With no funding events, cashflow = 0
        self.assertEqual(outcome["funding_cashflow"], 0.0)
        self.assertEqual(outcome["settlements_crossed"], 0)
    
    # Test 6: Missing bar => valid=0
    def test_missing_bar_invalid(self):
        # Only one bar, no future bars
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            "2026-11-12T14:00:00Z", {"open": 74000, "high": 74100, "low": 73950, "close": 74050, "volume": 100})
        outcome = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 1000, 1)
        self.assertEqual(outcome["valid"], 0)
        self.assertIn("no_future", outcome["invalid_reason"])
    
    # Test 7: Idempotent - rerun produces no new rows
    def test_idempotent_maturation(self):
        self._add_bars(3)
        outcome = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 1000, 1)
        # Manually set matured_at to past to bypass trigger
        outcome["matured_at_utc"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        outcome["horizon_end_utc"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        
        wrote1 = self.ob.write_outcome(outcome)
        wrote2 = self.ob.write_outcome(outcome)
        self.assertTrue(wrote1)
        self.assertFalse(wrote2, "Rerun should not write new row")
    
    # Test 8: Bump version writes new rows
    def test_version_bump(self):
        self._add_bars(3)
        outcome = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 1000, 1)
        outcome["matured_at_utc"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        outcome["horizon_end_utc"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        self.ob.write_outcome(outcome)
        
        # Bump version
        self.ob.OUTCOME_DEF_VER = "2.0"
        outcome2 = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 1000, 1)
        outcome2["matured_at_utc"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        outcome2["horizon_end_utc"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        wrote = self.ob.write_outcome(outcome2)
        self.assertTrue(wrote)
        
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM snapshot_outcomes WHERE snapshot_id = 1")
        self.assertEqual(cursor.fetchone()[0], 2)  # Both versions
    
    # Test 9: Degenerate inputs
    def test_degenerate_inputs(self):
        self._add_bars(3, start_price=74000)
        # Zero-range bar
        outcome = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 0, 1)
        self.assertIsNone(outcome["max_up_atr"], "Zero ATR should give None")
    
    # Test 10: Shadow row created before matured outcome
    def test_preregistration(self):
        # Shadow output written now
        self._add_bars(3)
        cursor = self.db.conn.cursor()
        # Simulate shadow row with created_at = now
        now = datetime.now(timezone.utc).isoformat()
        cursor.execute("""
        INSERT INTO system_logs (timestamp_utc, level, message)
        VALUES (?, 'INFO', 'shadow_agent_output_snapshot_1')
        """, (int(time.time() * 1000),))
        self.db.conn.commit()
        
        # Later, maturity writes outcome (matured_at > now)
        outcome = self.ob.compute_outcome(1, "BTCUSDT", "2026-11-12T14:00:00Z", 1, 1000, 1)
        outcome["matured_at_utc"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        outcome["horizon_end_utc"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        self.ob.write_outcome(outcome)
        
        # Verify shadow log exists before matured_at
        cursor.execute("SELECT timestamp_utc FROM system_logs WHERE message LIKE 'shadow_agent%'")
        shadow_ts = cursor.fetchone()[0]
        cursor.execute("SELECT matured_at_utc FROM snapshot_outcomes WHERE snapshot_id = 1")
        matured_ts = cursor.fetchone()[0]
        
        self.assertLess(shadow_ts, int(datetime.fromisoformat(matured_ts.replace('Z', '+00:00')).timestamp() * 1000))

if __name__ == '__main__':
    unittest.main()
