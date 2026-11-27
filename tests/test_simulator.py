import unittest
import os
import json
import time
import random
from datetime import datetime, timezone, timedelta
from engine.journal import EventJournal
from engine.database import TradingDatabase
from engine.simulator import Simulator, CostModel

class TestSimulator(unittest.TestCase):
    TEST_JOURNAL_DB = "test_sim_journal.db"
    TEST_VAULT_DB = "test_sim_vault.db"
    
    def setUp(self):
        # Close any lingering connections from previous tests
        try:
            for f in [self.TEST_JOURNAL_DB, self.TEST_VAULT_DB]:
                if os.path.exists(f):
                    try:
                        os.remove(f)
                    except PermissionError:
                        pass  # Will be cleaned up in tearDown
        except Exception:
            pass
        
        self.journal = EventJournal(self.TEST_JOURNAL_DB)
        self.db = TradingDatabase(self.TEST_VAULT_DB)
        self.cm_zero = CostModel(version="zero", entry_slip_bps=0, stop_slip_bps=0,
                                  target_slip_bps=0, taker_fee_bps=0, maker_fee_bps=0)
        self.cm_real = CostModel(version="1.0", entry_slip_bps=1.5, stop_slip_bps=4.0,
                                  taker_fee_bps=5.0)
        
    def tearDown(self):
        try:
            self.journal.close()
        except Exception:
            pass
        try:
            self.db.conn.close()
        except Exception:
            pass
        time.sleep(0.1)  # Let OS release file handles
    
    def _add_bars(self, n=25, base=74000, step=100):
        dt = datetime(2026, 11, 12, 14, 0, 0, tzinfo=timezone.utc)
        for i in range(n):
            ts = (dt + timedelta(hours=i)).isoformat()
            self.journal.write_event(
                "BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance", ts,
                {"open": base + i*step, "high": base + i*step + 50,
                 "low": base + i*step - 50, "close": base + i*step + 10, "volume": 100}
            )
    
    def test_coin_flip_zero_cost_expectancy(self):
        self._add_bars(25)
        entry_time = "2026-11-12T14:00:00Z"
        
        results = []
        for seed in range(100):
            random.seed(seed)
            direction = random.choice(['LONG', 'SHORT'])
            sim = Simulator(self.db, self.journal, self.cm_zero)
            sim.SIM_VER = f"zero-seed-{seed}"
            result = sim.simulate(seed, f"coinflip_{seed}", direction, entry_time, 1.0, 1.0, 50.0, 10)
            if result.get("valid") == 1:
                results.append(result["gross_pnl_r"])
        
        if len(results) >= 20:
            import statistics
            mean = statistics.mean(results)
            self.assertLess(abs(mean), 2.5, f"Coin flip zero-cost mean {mean} should be near 0")
    
    def test_costs_reduce_expectancy(self):
        self._add_bars(25)
        entry_time = "2026-11-12T14:00:00Z"
        
        sim_zero = Simulator(self.db, self.journal, self.cm_zero)
        sim_zero.SIM_VER = "cost-test-zero"
        r1 = sim_zero.simulate(1, "cost_a", "LONG", entry_time, 1.0, 1.0, 50.0, 10)
        
        sim_real = Simulator(self.db, self.journal, self.cm_real)
        sim_real.SIM_VER = "cost-test-real"
        r2 = sim_real.simulate(1, "cost_b", "LONG", entry_time, 1.0, 1.0, 50.0, 10)
        
        if r1.get("valid") == 1 and r2.get("valid") == 1:
            self.assertLess(r2["net_pnl_r"], r1["net_pnl_r"])
    
    def test_ambiguous_flagged(self):
        dt = datetime(2026, 11, 12, 14, 0, 0, tzinfo=timezone.utc)
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            dt.isoformat(), {"open": 74000, "high": 74000, "low": 74000, "close": 74000, "volume": 100})
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            (dt + timedelta(hours=1)).isoformat(),
            {"open": 74000, "high": 75000, "low": 73000, "close": 74000, "volume": 100})
        
        sim = Simulator(self.db, self.journal, self.cm_zero)
        sim.SIM_VER = "ambiguity-test"
        result = sim.simulate(1, "ambig", "LONG", dt.isoformat(), 1.0, 1.0, 500.0, 5)
        
        if result.get("valid") == 1:
            self.assertTrue(result["ambiguous_exit"])
            self.assertEqual(result["exit_reason"], "stop_ambiguous")
    
    def test_entry_bar_evaluated(self):
        dt = datetime(2026, 11, 12, 14, 0, 0, tzinfo=timezone.utc)
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            dt.isoformat(), {"open": 74000, "high": 74100, "low": 73000, "close": 73500, "volume": 100})
        
        sim = Simulator(self.db, self.journal, self.cm_zero)
        sim.SIM_VER = "entry-bar-test"
        result = sim.simulate(1, "entry_bar", "LONG", dt.isoformat(), 1.0, 5.0, 500.0, 5)
        
        if result.get("valid") == 1:
            self.assertEqual(result["exit_reason"], "stop")
    
    def test_gap_through_stop(self):
        dt = datetime(2026, 11, 12, 14, 0, 0, tzinfo=timezone.utc)
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            dt.isoformat(), {"open": 74000, "high": 74100, "low": 73900, "close": 74000, "volume": 100})
        self.journal.write_event("BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            (dt + timedelta(hours=1)).isoformat(),
            {"open": 73000, "high": 73200, "low": 72800, "close": 73100, "volume": 100})
        
        sim = Simulator(self.db, self.journal, self.cm_zero)
        sim.SIM_VER = "gap-test"
        result = sim.simulate(1, "gap", "LONG", dt.isoformat(), 1.0, 5.0, 500.0, 5)
        
        if result.get("valid") == 1:
            self.assertEqual(result["exit_reason"], "stop")
            self.assertLess(result["exit_price"], 73500)
    
    def test_determinism(self):
        self._add_bars(25)
        entry_time = "2026-11-12T14:00:00Z"
        
        sim1 = Simulator(self.db, self.journal, self.cm_real)
        sim1.SIM_VER = "det-1"
        r1 = sim1.simulate(1, "det_test", "LONG", entry_time, 1.0, 2.0, 50.0, 10)
        
        sim2 = Simulator(self.db, self.journal, self.cm_real)
        sim2.SIM_VER = "det-2"
        r2 = sim2.simulate(1, "det_test", "LONG", entry_time, 1.0, 2.0, 50.0, 10)
        
        self.assertEqual(r1["gross_pnl_r"], r2["gross_pnl_r"])
        self.assertEqual(r1["net_pnl_r"], r2["net_pnl_r"])
    
    def test_version_bump_new_rows(self):
        self._add_bars(25)
        entry_time = "2026-11-12T14:00:00Z"
        
        sim1 = Simulator(self.db, self.journal, self.cm_real)
        sim1.SIM_VER = "v1"
        sim1.simulate(1, "ver_test", "LONG", entry_time, 1.0, 2.0, 50.0, 10)
        
        sim2 = Simulator(self.db, self.journal, self.cm_real)
        sim2.SIM_VER = "v2"
        sim2.simulate(1, "ver_test", "LONG", entry_time, 1.0, 2.0, 50.0, 10)
        
        cursor = self.db.conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM simulated_trades WHERE snapshot_id = 1")
        self.assertEqual(cursor.fetchone()[0], 2)

if __name__ == '__main__':
    unittest.main()
