import unittest
import os
import json
import time
from datetime import datetime, timezone, timedelta
from engine.journal import EventJournal
from engine.database import TradingDatabase
from engine.simulator import Simulator, CostModel
from engine.baselines import EMABaseline
from engine.configs import ConfigRegistry

class TestEMABaseline(unittest.TestCase):
    TEST_VAULT_DB = "test_ema_vault.db"
    
    def setUp(self):
        if os.path.exists(self.TEST_VAULT_DB):
            try:
                os.remove(self.TEST_VAULT_DB)
            except PermissionError:
                pass
        self.db = TradingDatabase(self.TEST_VAULT_DB)
    
    def tearDown(self):
        try:
            self.db.conn.close()
        except Exception:
            pass
        time.sleep(0.1)
    
    def _make_features(self, ema9, ema21):
        return {
            "ema_9": {"value": ema9, "valid": True, "reason": "ok"},
            "ema_21": {"value": ema21, "valid": True, "reason": "ok"},
        }
    
    def _warmup(self, baseline, ema9=74000, ema21=74100, n=63):
        """Feed n warm-up bars (bearish by default). All should return WAIT."""
        for i in range(n):
            result = baseline.evaluate(self._make_features(ema9, ema21))
            assert result["action"] == "WAIT", f"Warmup bar {i+1} should be WAIT, got {result}"
    
    # Test 1: Cross on bar t => signal at t, entry at t+1 open
    def test_cross_timing(self):
        b = EMABaseline()
        b.reset()
        self._warmup(b)  # 63 bars bearish (ema9 < ema21, prev_sign = -1)
        
        # Now bar 64: bullish cross
        decision = b.evaluate(self._make_features(74200, 74100))
        self.assertEqual(decision["action"], "ENTER")
        self.assertEqual(decision["direction"], "LONG")
    
    # Test 2: No signals during warm-up
    def test_warmup(self):
        b = EMABaseline()
        b.reset()
        features = {"ema_9": {"value": 74000, "valid": False, "reason": "insufficient_bars"},
                    "ema_21": {"value": 74100, "valid": False, "reason": "insufficient_bars"}}
        # Even with invalid features, warm-up returns WAIT
        result = b.evaluate(features)
        self.assertEqual(result["action"], "WAIT")
    
    # Test 3: Tie handling - equal EMAs hold previous state
    def test_tie_handling(self):
        b = EMABaseline()
        b.reset()
        self._warmup(b)  # 63 bars bearish, prev_sign = -1
        # Now feed a cross up to bullish (should ENTER)
        decision = b.evaluate(self._make_features(74200, 74100))
        self.assertEqual(decision["action"], "ENTER")
        self.assertEqual(b._signal._prev_sign, 1)
        # Now feed a tie - should HOLD (no signal), stay bullish
        decision = b.evaluate(self._make_features(74100, 74100))
        self.assertEqual(decision["action"], "HOLD")
        self.assertEqual(b._signal._prev_sign, 1)
    
    # Test 4: Forming bar immunity - invalid features produce WAIT post-warmup
    def test_forming_bar_immunity(self):
        b = EMABaseline()
        b.reset()
        self._warmup(b)  # 63 bars
        features = {"ema_9": {"value": 74000, "valid": False, "reason": "forming"},
                    "ema_21": {"value": 74100, "valid": False, "reason": "forming"}}
        result = b.evaluate(features)
        self.assertEqual(result["action"], "WAIT")
    
    # Test 5: Snapshot-only input
    def test_snapshot_only_input(self):
        import inspect
        sig = inspect.signature(EMABaseline.evaluate)
        params = list(sig.parameters.keys())
        self.assertEqual(params, ['self', 'features'])
    
    # Test 6: Reversal - opposite cross produces exit then entry
    def test_reversal(self):
        b = EMABaseline()
        b.reset()
        self._warmup(b)  # 63 bars bearish
        # Cross up to bullish
        decision = b.evaluate(self._make_features(74200, 74100))
        self.assertEqual(decision["action"], "ENTER")
        self.assertEqual(decision["direction"], "LONG")
        # Cross down to bearish (bar after)
        decision2 = b.evaluate(self._make_features(74000, 74100))
        self.assertEqual(decision2["action"], "ENTER")
        self.assertEqual(decision2["direction"], "SHORT")
    
    # Test 7: One position at a time - no new entry without a cross
    def test_one_position_at_a_time(self):
        b = EMABaseline()
        b.reset()
        self._warmup(b)
        # First cross up - ENTER
        decision = b.evaluate(self._make_features(74200, 74100))
        self.assertEqual(decision["action"], "ENTER")
        # Next bar still bullish - HOLD (no new entry)
        decision2 = b.evaluate(self._make_features(74250, 74100))
        self.assertEqual(decision2["action"], "HOLD")
    
    # Test 8: Reference cross-check - matches independent implementation with warm-up
    def test_reference_cross_check(self):
        # Build a series with warm-up + a few cross events
        # 63 warmup bars bearish, then bullish, bearish, bullish
        fast_series = [1] * 63 + [4, 3, 2, 1, 4]
        slow_series = [2] * 63 + [2, 2, 2, 2, 2]
        
        # Reference (with warm-up logic)
        expected_crosses = []
        prev_sign = None
        for i, (f, s) in enumerate(zip(fast_series, slow_series)):
            diff = f - s
            current_sign = 0 if abs(diff) < 1e-9 else (1 if diff > 0 else -1)
            if i < 63:
                # Warm-up: track sign but no signal
                prev_sign = current_sign
                continue
            if prev_sign is None:
                prev_sign = current_sign
                continue
            if prev_sign <= 0 and current_sign > 0:
                expected_crosses.append("LONG")
            elif prev_sign >= 0 and current_sign < 0:
                expected_crosses.append("SHORT")
            prev_sign = current_sign
        
        # Baseline
        b = EMABaseline()
        b.reset()
        actual = []
        for f, s in zip(fast_series, slow_series):
            dec = b.evaluate(self._make_features(f, s))
            if dec["action"] == "ENTER":
                actual.append(dec["direction"])
        
        self.assertEqual(expected_crosses, actual, f"Baseline {actual} should match reference {expected_crosses}")
    
    # Test 9: Freeze enforcement
    def test_freeze_enforcement(self):
        registry = ConfigRegistry(self.db)
        b = EMABaseline()
        config = b.config_hash_inputs()
        registry.freeze(b.CONFIG_ID, b.CONFIG_VER, config)
        self.assertTrue(registry.verify(b.CONFIG_ID, config))
        
        modified = dict(config)
        modified["fast_period"] = 10
        with self.assertRaises(ValueError):
            registry.freeze(b.CONFIG_ID, b.CONFIG_VER, modified)

if __name__ == '__main__':
    unittest.main()
