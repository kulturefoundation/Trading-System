import unittest
import os
import time
from engine.database import TradingDatabase
from engine.baselines import EMABaseline

class TestEMAWarmup(unittest.TestCase):
    TEST_VAULT_DB = "test_warmup_vault.db"
    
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
    
    def test_no_signals_during_warmup(self):
        b = EMABaseline()
        b.reset()
        for i in range(63):
            result = b.evaluate(self._make_features(74000, 74100))
            self.assertEqual(result["action"], "WAIT", f"Bar {i+1}: expected WAIT, got {result}")
        result = b.evaluate(self._make_features(74200, 74100))
        self.assertEqual(result["action"], "ENTER", f"Bar 64: expected ENTER, got {result}")
    
    def test_warmup_length_is_63(self):
        b = EMABaseline()
        self.assertEqual(b._signal.warm_up_bars, 63)

if __name__ == '__main__':
    unittest.main()
