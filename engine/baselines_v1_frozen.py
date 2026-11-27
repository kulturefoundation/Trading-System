"""
Baseline strategies that read ONLY snapshot features.
No raw bars. No lookahead. By construction.
"""

class EMABaseline:
    CONFIG_ID = "ema_9_21_long_short_v2"
    CONFIG_VER = "2.0"
    
    def __init__(self, feature_set_ver="f2", fast_period=9, slow_period=21,
                 stop_atr_mult=1.5, allow_short=True):
        self.feature_set_ver = feature_set_ver
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.stop_atr_mult = stop_atr_mult
        self.allow_short = allow_short
        self.warm_up_bars = 3 * slow_period
        self._bar_count = 0
        self._prev_sign = None
    
    def config_hash_inputs(self):
        return {
            "config_id": self.CONFIG_ID,
            "config_ver": self.CONFIG_VER,
            "feature_set_ver": self.feature_set_ver,
            "fast_period": self.fast_period,
            "slow_period": self.slow_period,
            "stop_atr_mult": self.stop_atr_mult,
            "allow_short": self.allow_short,
            "timeframe": "1h",
            "signal": "sign(ema_fast - ema_slow), cross = sign change",
            "tie_handling": "sign=0 holds previous state, no signal",
            "entry_ref": "next_bar_open",
            "exit": "opposite_cross_or_stop",
            "positioning": "one_position_at_a_time",
            "warm_up_bars": self.warm_up_bars,
        }
    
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
        self._bar_count += 1
        current_sign = self._compute_sign(features)
        
        if self._bar_count <= self.warm_up_bars:
            if current_sign is not None:
                self._prev_sign = current_sign
            return {"action": "WAIT", "reason": f"warmup:{self._bar_count}/{self.warm_up_bars}"}
        
        if current_sign is None:
            return {"action": "WAIT", "reason": "invalid_features"}
        
        if self._prev_sign is None:
            self._prev_sign = current_sign
            return {"action": "HOLD", "reason": "initialized"}
        
        crossed_up = (self._prev_sign <= 0 and current_sign > 0)
        crossed_down = (self._prev_sign >= 0 and current_sign < 0)
        
        self._prev_sign = current_sign
        
        if crossed_up:
            return {"action": "ENTER", "direction": "LONG", "stop_atr_mult": self.stop_atr_mult}
        if crossed_down and self.allow_short:
            return {"action": "ENTER", "direction": "SHORT", "stop_atr_mult": self.stop_atr_mult}
        if crossed_down and not self.allow_short:
            return {"action": "EXIT", "reason": "cross_down_long_only"}
        
        return {"action": "HOLD"}
    
    def reset(self):
        self._bar_count = 0
        self._prev_sign = None
