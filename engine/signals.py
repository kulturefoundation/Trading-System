"""
Shared EMA signal logic.
Must reproduce v1 EMABaseline payload EXACTLY, including which keys are present.
v1 returns:
  WAIT:  {"action": "WAIT", "reason": "warmup:N/63"} or {"action": "WAIT", "reason": "invalid_features"}
  HOLD:  {"action": "HOLD"}  (no reason)
  ENTER: {"action": "ENTER", "direction": "LONG"|"SHORT"}  (no reason)
"""


class EMASignal:
    def __init__(self, fast_period=9, slow_period=21, warm_up_bars=None):
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.warm_up_bars = warm_up_bars if warm_up_bars is not None else (3 * slow_period)
        self._bar_count = 0
        self._prev_sign = None
    
    def _compute_sign(self, features):
        ema_fast = features.get(f"ema_{self.fast_period}")
        ema_slow = features.get(f"ema_{self.slow_period}")
        if ema_fast is None or ema_slow is None:
            return None
        if not ema_fast.get("valid") or not ema_slow.get("valid"):
            return None
        diff = ema_fast["value"] - ema_slow["value"]
        if abs(diff) < 1e-9:
            return 0 if self._prev_sign is None else self._prev_sign
        return 1 if diff > 0 else -1
    
    def evaluate(self, features):
        """
        Must match v1 EMABaseline payload exactly.
        """
        self._bar_count += 1
        
        current_sign = self._compute_sign(features)
        
        # Warm-up: track sign but no signal
        if self._bar_count <= self.warm_up_bars:
            if current_sign is not None:
                self._prev_sign = current_sign
            return {"action": "WAIT", "reason": f"warmup:{self._bar_count}/{self.warm_up_bars}"}
        
        if current_sign is None:
            return {"action": "WAIT", "reason": "invalid_features"}
        
        if self._prev_sign is None:
            self._prev_sign = current_sign
            return {"action": "HOLD"}
        
        crossed_up = (self._prev_sign <= 0 and current_sign > 0)
        crossed_down = (self._prev_sign >= 0 and current_sign < 0)
        self._prev_sign = current_sign
        
        if crossed_up:
            return {"action": "ENTER", "direction": "LONG"}
        if crossed_down:
            return {"action": "ENTER", "direction": "SHORT"}
        
        return {"action": "HOLD"}
    
    def reset(self):
        self._bar_count = 0
        self._prev_sign = None
