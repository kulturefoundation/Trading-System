"""
EMABaseline v2: thin wrapper around EMASignal.
Attaches strategy-level parameters (stop_atr_mult) on ENTER.
Must still reproduce the v1 fixture at record level (excluding stop_atr_mult,
which the fixture captured as empty).
"""
from engine.signals import EMASignal


class EMABaseline:
    CONFIG_ID = "ema_9_21_long_short_v2"
    CONFIG_VER = "2.0"
    
    def __init__(self, feature_set_ver="f2", fast_period=9, slow_period=21,
                 stop_atr_mult=1.5, allow_short=True):
        self.feature_set_ver = feature_set_ver
        self.stop_atr_mult = stop_atr_mult
        self.allow_short = allow_short
        self._signal = EMASignal(fast_period=fast_period, slow_period=slow_period)
    
    def config_hash_inputs(self):
        return {
            "config_id": self.CONFIG_ID,
            "config_ver": self.CONFIG_VER,
            "feature_set_ver": self.feature_set_ver,
            "fast_period": self._signal.fast_period,
            "slow_period": self._signal.slow_period,
            "stop_atr_mult": self.stop_atr_mult,
            "allow_short": self.allow_short,
            "warm_up_bars": self._signal.warm_up_bars,
        }
    
    def evaluate(self, features):
        decision = self._signal.evaluate(features)
        
        # Attach strategy-level parameters on ENTER
        if decision["action"] == "ENTER":
            # Filter for long-only if allow_short is False
            if decision["direction"] == "SHORT" and not self.allow_short:
                return {"action": "HOLD"}
            decision["stop_atr_mult"] = self.stop_atr_mult
        
        return decision
    
    def reset(self):
        self._signal.reset()
