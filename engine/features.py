import json
import hashlib
import math
from datetime import datetime, timezone

class FeatureBuilder:
    def __init__(self, journal):
        self.journal = journal
    
    def get_events_up_to(self, seq_cutoff, symbol, event_types=None):
        cursor = self.journal.conn.cursor()
        query = """
        SELECT seq, event_type, event_time_utc, payload_json, source
        FROM event_journal
        WHERE seq <= ? AND symbol = ?
        """
        params = [seq_cutoff, symbol]
        if event_types:
            placeholders = ','.join(['?'] * len(event_types))
            query += f" AND event_type IN ({placeholders})"
            params.extend(event_types)
        query += " ORDER BY seq ASC"
        cursor.execute(query, params)
        return [{"seq": r[0], "event_type": r[1], "event_time_utc": r[2],
                 "payload": json.loads(r[3]), "source": r[4]} for r in cursor.fetchall()]
    
    def compute_atr(self, bars, period=14, method="wilder"):
        if len(bars) < period + 1:
            return (None, False, f"insufficient_bars: need {period+1}, got {len(bars)}")
        trs = []
        for i in range(1, len(bars)):
            high = bars[i]["payload"]["high"]
            low = bars[i]["payload"]["low"]
            prev_close = bars[i-1]["payload"]["close"]
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
            trs.append(tr)
        if len(trs) < period:
            return (None, False, "insufficient_trs")
        if method == "wilder":
            atr = sum(trs[:period]) / period
            for tr in trs[period:]:
                atr = (atr * (period - 1) + tr) / period
        else:
            atr = sum(trs[-period:]) / period
        return (atr, True, "ok")
    
    def compute_ema(self, bars, period):
        if len(bars) < period:
            return (None, False, f"insufficient_bars: need {period}, got {len(bars)}")
        closes = [b["payload"]["close"] for b in bars]
        seed = sum(closes[:period]) / period
        multiplier = 2 / (period + 1)
        ema = seed
        for price in closes[period:]:
            ema = (price - ema) * multiplier + ema
        return (ema, True, "ok")
    
    def compute_ema_slope(self, bars, period, lookback=1):
        if len(bars) < period + lookback:
            return (None, False, "insufficient_bars")
        ema_now, valid, _ = self.compute_ema(bars, period)
        if not valid:
            return (None, False, "ema_invalid")
        ema_past, valid_past, _ = self.compute_ema(bars[:-lookback], period)
        if not valid_past:
            return (None, False, "ema_past_invalid")
        return ((ema_now - ema_past) / lookback, True, "ok")
    
    def compute_funding_percentile(self, funding_events, min_obs=180):
        if len(funding_events) < min_obs:
            return (None, False, f"insufficient_obs: need {min_obs}, got {len(funding_events)}")
        rates = [e["payload"]["funding_rate"] for e in funding_events]
        current = rates[-1]
        count_below = sum(1 for r in rates[:-1] if r < current)
        return ((count_below / (len(rates) - 1)) * 100, True, "ok")
    
    def build_snapshot(self, symbol, seq_cutoff, bar_close_utc):
        bars = self.get_events_up_to(seq_cutoff, symbol, ["BAR_CLOSE"])
        funding_events = self.get_events_up_to(seq_cutoff, symbol, ["FUNDING"])
        
        features = {}
        
        atr, valid, reason = self.compute_atr(bars, 14)
        features["atr_14"] = {"value": round(atr, 4) if atr is not None else None, "valid": valid, "reason": reason}
        
        # EMA 9 (NEW)
        ema9, valid, reason = self.compute_ema(bars, 9)
        features["ema_9"] = {"value": round(ema9, 2) if ema9 is not None else None, "valid": valid, "reason": reason}
        
        ema21, valid, reason = self.compute_ema(bars, 21)
        features["ema_21"] = {"value": round(ema21, 2) if ema21 is not None else None, "valid": valid, "reason": reason}
        
        slope, valid, reason = self.compute_ema_slope(bars, 21, lookback=1)
        features["ema_21_slope"] = {"value": round(slope, 6) if slope is not None else None, "valid": valid, "reason": reason}
        
        if bars:
            features["close"] = {"value": bars[-1]["payload"]["close"], "valid": True, "reason": "ok"}
        else:
            features["close"] = {"value": None, "valid": False, "reason": "no_bars"}
        
        pct, valid, reason = self.compute_funding_percentile(funding_events, min_obs=180)
        features["funding_percentile"] = {"value": round(pct, 2) if pct is not None else None, "valid": valid, "reason": reason}
        
        features["oi_delta"] = {"value": None, "valid": False, "reason": "oi_live_only"}
        
        return features
    
    def compute_features_hash(self, features):
        canonical = json.dumps(features, sort_keys=True, separators=(',', ':'), allow_nan=False)
        return hashlib.sha256(canonical.encode('utf-8')).hexdigest()
