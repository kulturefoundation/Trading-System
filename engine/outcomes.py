import json
import hashlib
import math
from datetime import datetime, timezone
from engine.database import TradingDatabase

class OutcomeBuilder:
    """
    Computes forward outcomes for snapshots. Written AFTER horizon matures.
    Never runs inside the feature builder. Never reads outcome tables.
    """
    
    OUTCOME_DEF_VER = "1.0"
    
    def __init__(self, db, journal):
        self.db = db
        self.journal = journal
        self._ensure_table()
    
    def _ensure_table(self):
        cursor = self.db.conn.cursor()
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS snapshot_outcomes (
            snapshot_id INTEGER NOT NULL,
            horizon TEXT NOT NULL,
            outcome_def_ver TEXT NOT NULL,
            entry_ref_method TEXT NOT NULL,
            entry_ref_price REAL,
            entry_ref_time_utc TEXT,
            fwd_return REAL,
            fwd_return_atr REAL,
            max_up REAL,
            max_down REAL,
            max_up_atr REAL,
            max_down_atr REAL,
            t_max_up_utc TEXT,
            t_max_down_utc TEXT,
            funding_cashflow REAL DEFAULT 0.0,
            settlements_crossed INTEGER DEFAULT 0,
            valid INTEGER DEFAULT 1,
            invalid_reason TEXT,
            horizon_end_utc TEXT,
            matured_at_utc TEXT NOT NULL,
            PRIMARY KEY(snapshot_id, horizon, outcome_def_ver)
        )
        """)
        
        # Trigger: no writes before horizon ends
        cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS prevent_early_maturation
        BEFORE INSERT ON snapshot_outcomes
        WHEN NEW.matured_at_utc < NEW.horizon_end_utc
        BEGIN
            SELECT RAISE(ABORT, 'Outcome cannot be written before horizon ends.');
        END;
        """)
        
        # Immutability
        cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS prevent_outcome_update
        BEFORE UPDATE ON snapshot_outcomes
        BEGIN
            SELECT RAISE(ABORT, 'Updates to snapshot_outcomes are forbidden.');
        END;
        """)
        
        self.db.conn.commit()
    
    def compute_outcome(self, snapshot_id, symbol, bar_close_utc, seq_cutoff, atr_at_snapshot, horizon_hours):
        """
        Compute forward outcome for a snapshot. Returns dict or None if invalid.
        """
        horizon_ms = horizon_hours * 60 * 60 * 1000
        bar_close_dt = datetime.fromisoformat(bar_close_utc.replace('Z', '+00:00'))
        horizon_end_dt = bar_close_dt.timestamp() * 1000 + horizon_ms
        horizon_end_utc = datetime.fromtimestamp(horizon_end_dt / 1000, tz=timezone.utc).isoformat()
        
        # Fetch all bars for symbol after snapshot
        cursor = self.journal.conn.cursor()
        cursor.execute("""
        SELECT seq, event_time_utc, payload_json
        FROM event_journal
        WHERE symbol = ? AND event_type = 'BAR_CLOSE'
          AND event_time_utc > ?
        ORDER BY seq ASC
        """, (symbol, bar_close_utc))
        
        future_bars = []
        for row in cursor.fetchall():
            bar_dt = datetime.fromisoformat(row[1].replace('Z', '+00:00'))
            if bar_dt.timestamp() * 1000 > horizon_end_dt:
                break
            future_bars.append({"seq": row[0], "time": row[1], "payload": json.loads(row[2])})
        
        if not future_bars:
            return {
                "snapshot_id": snapshot_id, "horizon": f"{horizon_hours}h",
                "outcome_def_ver": self.OUTCOME_DEF_VER,
                "entry_ref_method": "next_bar_open", "entry_ref_price": None,
                "entry_ref_time_utc": None, "fwd_return": None, "fwd_return_atr": None,
                "max_up": None, "max_down": None, "max_up_atr": None, "max_down_atr": None,
                "t_max_up_utc": None, "t_max_down_utc": None,
                "funding_cashflow": 0.0, "settlements_crossed": 0,
                "valid": 0, "invalid_reason": "no_future_bars",
                "horizon_end_utc": horizon_end_utc,
                "matured_at_utc": datetime.now(timezone.utc).isoformat()
            }
        
        # Entry reference: next bar's open
        entry_price = future_bars[0]["payload"]["open"]
        entry_time = future_bars[0]["time"]
        
        if entry_price is None or entry_price <= 0:
            return self._invalid(snapshot_id, horizon_hours, horizon_end_utc, "invalid_entry_price")
        
        # Compute excursions
        max_up = 0.0
        max_down = 0.0
        t_max_up = None
        t_max_down = None
        
        for bar in future_bars:
            high = bar["payload"]["high"]
            low = bar["payload"]["low"]
            
            up = high - entry_price
            down = entry_price - low
            
            if up > max_up:
                max_up = up
                t_max_up = bar["time"]
            if down > max_down:
                max_down = down
                t_max_down = bar["time"]
        
        # Terminal return
        last_close = future_bars[-1]["payload"]["close"]
        fwd_return = (last_close - entry_price) / entry_price
        
        # ATR normalization (uses snapshot ATR, not future)
        if atr_at_snapshot and atr_at_snapshot > 0:
            fwd_return_atr = fwd_return * entry_price / atr_at_snapshot
            max_up_atr = max_up / atr_at_snapshot
            max_down_atr = max_down / atr_at_snapshot
        else:
            fwd_return_atr = None
            max_up_atr = None
            max_down_atr = None
        
        return {
            "snapshot_id": snapshot_id, "horizon": f"{horizon_hours}h",
            "outcome_def_ver": self.OUTCOME_DEF_VER,
            "entry_ref_method": "next_bar_open",
            "entry_ref_price": entry_price, "entry_ref_time_utc": entry_time,
            "fwd_return": round(fwd_return, 8),
            "fwd_return_atr": round(fwd_return_atr, 6) if fwd_return_atr is not None else None,
            "max_up": round(max_up, 2), "max_down": round(max_down, 2),
            "max_up_atr": round(max_up_atr, 6) if max_up_atr is not None else None,
            "max_down_atr": round(max_down_atr, 6) if max_down_atr is not None else None,
            "t_max_up_utc": t_max_up, "t_max_down_utc": t_max_down,
            "funding_cashflow": 0.0, "settlements_crossed": 0,
            "valid": 1, "invalid_reason": None,
            "horizon_end_utc": horizon_end_utc,
            "matured_at_utc": datetime.now(timezone.utc).isoformat()
        }
    
    def _invalid(self, snapshot_id, horizon_hours, horizon_end_utc, reason):
        return {
            "snapshot_id": snapshot_id, "horizon": f"{horizon_hours}h",
            "outcome_def_ver": self.OUTCOME_DEF_VER,
            "entry_ref_method": "next_bar_open", "entry_ref_price": None,
            "entry_ref_time_utc": None, "fwd_return": None, "fwd_return_atr": None,
            "max_up": None, "max_down": None, "max_up_atr": None, "max_down_atr": None,
            "t_max_up_utc": None, "t_max_down_utc": None,
            "funding_cashflow": 0.0, "settlements_crossed": 0,
            "valid": 0, "invalid_reason": reason,
            "horizon_end_utc": horizon_end_utc,
            "matured_at_utc": datetime.now(timezone.utc).isoformat()
        }
    
    def write_outcome(self, outcome):
        """Write outcome row. Idempotent: INSERT OR IGNORE."""
        cursor = self.db.conn.cursor()
        cursor.execute("""
        INSERT OR IGNORE INTO snapshot_outcomes (
            snapshot_id, horizon, outcome_def_ver, entry_ref_method,
            entry_ref_price, entry_ref_time_utc, fwd_return, fwd_return_atr,
            max_up, max_down, max_up_atr, max_down_atr,
            t_max_up_utc, t_max_down_utc, funding_cashflow, settlements_crossed,
            valid, invalid_reason, horizon_end_utc, matured_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            outcome["snapshot_id"], outcome["horizon"], outcome["outcome_def_ver"],
            outcome["entry_ref_method"], outcome["entry_ref_price"], outcome["entry_ref_time_utc"],
            outcome["fwd_return"], outcome["fwd_return_atr"],
            outcome["max_up"], outcome["max_down"],
            outcome["max_up_atr"], outcome["max_down_atr"],
            outcome["t_max_up_utc"], outcome["t_max_down_utc"],
            outcome["funding_cashflow"], outcome["settlements_crossed"],
            outcome["valid"], outcome["invalid_reason"],
            outcome["horizon_end_utc"], outcome["matured_at_utc"]
        ))
        self.db.conn.commit()
        return cursor.rowcount > 0
