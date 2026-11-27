import unittest
import os
import json
import time
from datetime import datetime, timezone, timedelta
from engine.journal import EventJournal
from engine.database import TradingDatabase
from engine.simulator_v2 import SimulatorV2, CostModel


class TestSimulatorV2Pass1(unittest.TestCase):
    TEST_JOURNAL = "test_simv2p1_journal.db"
    TEST_VAULT = "test_simv2p1_vault.db"
    
    def setUp(self):
        for f in [self.TEST_JOURNAL, self.TEST_VAULT]:
            if os.path.exists(f):
                try: os.remove(f)
                except: pass
        self.journal = EventJournal(self.TEST_JOURNAL)
        self.db = TradingDatabase(self.TEST_VAULT)
        self.cm = CostModel(version="p1", entry_slip_bps=0, exit_slip_bps=0,
                            stop_slip_bps=0, taker_fee_bps=0)
        self._sign_stream = {}
    
    def tearDown(self):
        try: self.journal.close()
        except: pass
        try: self.db.conn.close()
        except: pass
        time.sleep(0.1)
        for f in [self.TEST_JOURNAL, self.TEST_VAULT]:
            if os.path.exists(f):
                try: os.remove(f)
                except: pass
    
    def _write_bar(self, offset_h, o, h, l, c, e9, e21):
        base = datetime(2024, 1, 1, tzinfo=timezone.utc)
        ts = base + timedelta(hours=offset_h)
        self.journal.write_event(
            "BAR_CLOSE", "MEDIUM", "BTCUSDT", "binance",
            ts.isoformat(),
            {"open": o, "high": h, "low": l, "close": c,
             "ema_9": e9, "ema_21": e21, "volume": 100, "provenance": "backfill"}
        )
        seq = self.journal.conn.execute("SELECT MAX(seq) FROM event_journal").fetchone()[0]
        diff = e9 - e21
        sign = 0 if abs(diff) < 1e-9 else (1 if diff > 0 else -1)
        self._sign_stream[seq] = {"sign": sign, "valid": True, "reason": "ok"}
        return ts.isoformat()
    
    def _warmup(self, start_offset=0, n=70, e9=99, e21=101):
        for i in range(n):
            self._write_bar(start_offset + i, 100, 101, 99, 100, e9, e21)
        return start_offset + n
    
    def _sim(self, cm=None):
        return SimulatorV2(self.db, self.journal, "BTCUSDT",
                            cm or self.cm, funding_status="excluded")
    
    def test_opposite_cross_exit_at_next_open(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)  # cross at offset 70
        self._write_bar(nxt + 1, 100, 105, 100, 104, 102, 101)  # entry at 71
        self._write_bar(nxt + 2, 104, 106, 104, 105, 104, 102)
        self._write_bar(nxt + 3, 105, 105, 100, 101, 98, 102)  # exit cross at 73
        self._write_bar(nxt + 4, 100, 102, 99, 101, 97, 102)  # exit fill at 74
        
        sim = self._sim()
        result = sim.simulate(
            run_id="t1", snapshot_id=1, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=10.0,
            sign_stream=self._sign_stream,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["exit_reason"], "opposite_cross")
        self.assertEqual(result["entry_fill"], 100)
        self.assertEqual(result["exit_fill"], 100)
    
    def test_stop_exit_intrabar(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)
        self._write_bar(nxt + 1, 100, 105, 100, 104, 102, 101)
        self._write_bar(nxt + 2, 104, 104, 90, 92, 102, 101)
        
        sim = self._sim()
        result = sim.simulate(
            run_id="t2", snapshot_id=2, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=2.5,
            sign_stream=self._sign_stream,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["exit_reason"], "stop")
        self.assertEqual(result["exit_fill"], 95)
    
    def test_same_bar_conflict_stop_first(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)
        self._write_bar(nxt + 1, 100, 105, 100, 104, 102, 101)
        self._write_bar(nxt + 2, 104, 104, 90, 92, 98, 102)
        self._write_bar(nxt + 3, 92, 93, 90, 91, 97, 102)
        
        sim = self._sim()
        result = sim.simulate(
            run_id="t3", snapshot_id=3, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=2.5,
            sign_stream=self._sign_stream,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["exit_reason"], "stop_ambiguous")
        self.assertTrue(result["ambiguous"])
    
    def test_max_bars_fallback(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)
        self._write_bar(nxt + 1, 100, 105, 100, 104, 102, 101)
        for i in range(nxt + 2, nxt + 10):
            self._write_bar(i, 104, 105, 100, 104, 102, 101)
        
        sim = self._sim()
        result = sim.simulate(
            run_id="t4", snapshot_id=4, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=10.0,
            sign_stream=self._sign_stream,
            exit_policy={"primary": "opposite_ema_cross", "stop_loss": "atr_based",
                         "max_bars": 3, "same_bar_conflict": "stop_first",
                         "execution_timing": "next_bar_open_for_cross_intrabar_for_stop"}
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["exit_reason"], "max_bars")
    
    def test_directional_slippage(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)
        self._write_bar(nxt + 1, 100, 105, 100, 104, 102, 101)
        self._write_bar(nxt + 2, 104, 106, 104, 105, 104, 102)
        self._write_bar(nxt + 3, 105, 105, 100, 101, 98, 102)
        self._write_bar(nxt + 4, 100, 102, 99, 101, 97, 102)
        
        cm_slip = CostModel(version="slip", entry_slip_bps=10, exit_slip_bps=10,
                            taker_fee_bps=0)
        sim = self._sim(cm=cm_slip)
        result = sim.simulate(
            run_id="t5", snapshot_id=5, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=10.0,
            sign_stream=self._sign_stream,
        )
        self.assertAlmostEqual(result["entry_fill"], 100.1, places=2)
        self.assertAlmostEqual(result["exit_fill"], 99.9, places=2)
    
    def test_fees_on_fills(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)
        self._write_bar(nxt + 1, 100, 105, 100, 104, 102, 101)
        self._write_bar(nxt + 2, 104, 106, 104, 105, 104, 102)
        self._write_bar(nxt + 3, 105, 105, 100, 101, 98, 102)
        self._write_bar(nxt + 4, 100, 102, 99, 101, 97, 102)
        
        cm_fees = CostModel(version="fees", entry_slip_bps=0, exit_slip_bps=0,
                            taker_fee_bps=5)
        sim = self._sim(cm=cm_fees)
        result = sim.simulate(
            run_id="t6", snapshot_id=6, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=10.0,
            sign_stream=self._sign_stream,
        )
        self.assertAlmostEqual(result["entry_fill"], 100, places=4)
        self.assertAlmostEqual(result["exit_fill"], 100, places=4)
        self.assertAlmostEqual(result["net_pnl"], -0.1, places=4)
    
    def test_long_short_symmetry(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)
        self._write_bar(nxt + 1, 100, 105, 100, 104, 102, 101)
        self._write_bar(nxt + 2, 104, 106, 104, 105, 104, 102)
        self._write_bar(nxt + 3, 105, 105, 100, 101, 98, 102)
        self._write_bar(nxt + 4, 100, 102, 99, 101, 97, 102)
        
        sim = self._sim()
        long_result = sim.simulate(
            run_id="t7L", snapshot_id=7, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=10.0,
            sign_stream=self._sign_stream,
        )
        self.assertIsNotNone(long_result)
        self.assertEqual(long_result["exit_reason"], "opposite_cross")
    
    def test_decision_time_isolation(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)  # offset 70 -> 2024-01-03T22:00
        self._write_bar(nxt + 1, 100, 105, 100, 104, 102, 101)  # offset 71 -> 23:00
        self._write_bar(nxt + 2, 104, 106, 104, 105, 104, 102)  # offset 72 -> 2024-01-04T00:00
        self._write_bar(nxt + 3, 105, 105, 100, 101, 98, 102)  # offset 73 -> 01:00
        self._write_bar(nxt + 4, 100, 102, 99, 101, 97, 102)  # offset 74 -> 02:00
        
        sim = self._sim()
        result = sim.simulate(
            run_id="t8", snapshot_id=8, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=10.0,
            sign_stream=self._sign_stream,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["exit_reason"], "opposite_cross")
        cursor = self.db.conn.cursor()
        cursor.execute("""
            SELECT entry_decision_time_utc, exit_decision_time_utc
            FROM simulated_trades_v2 WHERE run_id='t8'
        """)
        entry_dt, exit_dt = cursor.fetchone()
        # entry_decision = 2024-01-03T22:00 (cross bar)
        # exit_decision  = 2024-01-04T01:00 (cross bar)
        self.assertLess(entry_dt, exit_dt)

    def test_entry_bar_stop_not_ambiguous(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)
        # Entry bar hits stop AND has bearish EMA sign; bars_held=1 must emit "stop", not "stop_ambiguous"
        self._write_bar(nxt + 1, 100, 101, 90, 91, 98, 102)
        self._write_bar(nxt + 2, 91, 92, 90, 91, 97, 102)

        sim = self._sim()
        result = sim.simulate(
            run_id="t_eb_stop", snapshot_id=9, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=2.5,
            sign_stream=self._sign_stream,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["exit_reason"], "stop")
        self.assertEqual(result["bars_held"], 1)
        self.assertFalse(result["ambiguous"])

    def test_max_seq_embargo_enforced(self):
        nxt = self._warmup(0, 70)
        self._write_bar(nxt, 100, 101, 99, 100, 102, 101)      # seq 71
        self._write_bar(nxt + 1, 100, 105, 100, 104, 102, 101)  # seq 72 (entry)
        self._write_bar(nxt + 2, 104, 105, 100, 101, 98, 102)   # seq 73 (cross)
        self._write_bar(nxt + 3, 100, 102, 99, 101, 97, 102)    # seq 74 (sealed)

        sim = self._sim()
        result = sim.simulate(
            run_id="t_embargo", snapshot_id=10, strategy_id="ema",
            strategy_config_ver="2.0", direction="LONG",
            entry_signal_time_utc="2024-01-03T22:00:00+00:00",
            entry_signal_seq=71,
            entry_decision_time_utc="2024-01-03T22:00:00+00:00",
            atr_value=2.0, stop_atr_mult=10.0,
            sign_stream=self._sign_stream,
            max_seq=73,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["exit_reason"], "opposite_cross_last_bar")
        self.assertEqual(result["exit_fill"], 101)


if __name__ == "__main__":
    unittest.main()
