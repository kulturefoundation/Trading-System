import json
import hashlib
import random
from datetime import datetime, timezone

class CostModel:
    def __init__(self, version="1.0", entry_slip_bps=1.5, stop_slip_bps=4.0,
                 target_slip_bps=0.0, taker_fee_bps=5.0, maker_fee_bps=2.0):
        self.version = version
        self.entry_slip_bps = entry_slip_bps
        self.stop_slip_bps = stop_slip_bps
        self.target_slip_bps = target_slip_bps
        self.taker_fee_bps = taker_fee_bps
        self.maker_fee_bps = maker_fee_bps
    
    def round_trip_cost_bps(self):
        return (self.entry_slip_bps + self.stop_slip_bps +
                (self.taker_fee_bps * 2) + self.target_slip_bps)


class Simulator:
    SIM_VER = "1.0"
    
    def __init__(self, db, journal, cost_model):
        self.db = db
        self.journal = journal
        self.cost_model = cost_model
        self._ensure_table()
    
    def _ensure_table(self):
        cursor = self.db.conn.cursor()
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS simulated_trades (
            sim_id INTEGER PRIMARY KEY AUTOINCREMENT,
            snapshot_id INTEGER NOT NULL,
            cost_model_ver TEXT NOT NULL,
            sim_ver TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            direction TEXT NOT NULL,
            entry_utc TEXT NOT NULL,
            entry_price REAL NOT NULL,
            exit_utc TEXT,
            exit_price REAL,
            stop_price REAL,
            target_price REAL,
            exit_reason TEXT,
            bars_held INTEGER,
            gross_pnl_r REAL,
            net_pnl_r REAL,
            ambiguous_exit INTEGER DEFAULT 0,
            valid INTEGER DEFAULT 1,
            invalid_reason TEXT,
            created_at_utc TEXT NOT NULL,
            UNIQUE(snapshot_id, strategy_id, cost_model_ver, sim_ver)
        )
        """)
        cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS prevent_sim_update
        BEFORE UPDATE ON simulated_trades
        BEGIN
            SELECT RAISE(ABORT, 'Updates to simulated_trades forbidden.');
        END;
        """)
        self.db.conn.commit()
    
    def _apply_slip(self, price, side, bps):
        mult = 1 + (bps / 10000.0) if side == 'buy' else 1 - (bps / 10000.0)
        return price * mult
    
    def simulate(self, snapshot_id, strategy_id, direction, entry_bar_time,
                 stop_distance_atr, target_distance_atr, atr_value, max_bars=24):
        cursor = self.journal.conn.cursor()
        cursor.execute("""
        SELECT seq, event_time_utc, payload_json
        FROM event_journal
        WHERE symbol = 'BTCUSDT' AND event_type = 'BAR_CLOSE'
          AND event_time_utc >= ?
        ORDER BY seq ASC
        LIMIT ?
        """, (entry_bar_time, max_bars + 1))
        
        bars = [{"seq": r[0], "time": r[1], "payload": json.loads(r[2])} for r in cursor.fetchall()]
        
        if not bars:
            return self._invalid(snapshot_id, strategy_id, direction, "no_bars_available")
        
        entry_raw = bars[0]["payload"]["open"]
        entry_price = self._apply_slip(entry_raw, 'buy' if direction == 'LONG' else 'sell',
                                        self.cost_model.entry_slip_bps)
        entry_time = bars[0]["time"]
        
        if direction == 'LONG':
            stop_price = entry_price - (stop_distance_atr * atr_value)
            target_price = entry_price + (target_distance_atr * atr_value)
        else:
            stop_price = entry_price + (stop_distance_atr * atr_value)
            target_price = entry_price - (target_distance_atr * atr_value)
        
        for i, bar in enumerate(bars):
            high = bar["payload"]["high"]
            low = bar["payload"]["low"]
            open_p = bar["payload"]["open"]
            
            stop_hit, target_hit = False, False
            stop_fill, target_fill = None, None
            
            if direction == 'LONG':
                if open_p <= stop_price:
                    stop_hit, stop_fill = True, open_p
                else:
                    stop_hit, stop_fill = (low <= stop_price), stop_price
                target_hit, target_fill = (high >= target_price), target_price
            else:
                if open_p >= stop_price:
                    stop_hit, stop_fill = True, open_p
                else:
                    stop_hit, stop_fill = (high >= stop_price), stop_price
                target_hit, target_fill = (low <= target_price), target_price
            
            if stop_hit and target_hit:
                stop_fill = self._apply_slip(stop_fill, 'sell' if direction == 'LONG' else 'buy',
                                              self.cost_model.stop_slip_bps)
                gross_r = self._compute_r(entry_price, stop_fill, stop_distance_atr * atr_value, direction)
                net_r = gross_r - (self.cost_model.round_trip_cost_bps() / 10000.0) * entry_price / (stop_distance_atr * atr_value)
                return self._write(snapshot_id, strategy_id, direction, entry_time, entry_price,
                                    stop_price, target_price, stop_fill, bar["time"],
                                    'stop_ambiguous', i+1, gross_r, net_r, True)
            
            if stop_hit:
                stop_fill = self._apply_slip(stop_fill, 'sell' if direction == 'LONG' else 'buy',
                                              self.cost_model.stop_slip_bps)
                gross_r = self._compute_r(entry_price, stop_fill, stop_distance_atr * atr_value, direction)
                net_r = gross_r - (self.cost_model.round_trip_cost_bps() / 10000.0) * entry_price / (stop_distance_atr * atr_value)
                return self._write(snapshot_id, strategy_id, direction, entry_time, entry_price,
                                    stop_price, target_price, stop_fill, bar["time"],
                                    'stop', i+1, gross_r, net_r, False)
            
            if target_hit:
                target_fill = self._apply_slip(target_fill, 'sell' if direction == 'LONG' else 'buy',
                                                self.cost_model.target_slip_bps)
                gross_r = self._compute_r(entry_price, target_fill, stop_distance_atr * atr_value, direction)
                net_r = gross_r - (self.cost_model.round_trip_cost_bps() / 10000.0) * entry_price / (stop_distance_atr * atr_value)
                return self._write(snapshot_id, strategy_id, direction, entry_time, entry_price,
                                    stop_price, target_price, target_fill, bar["time"],
                                    'target', i+1, gross_r, net_r, False)
        
        last_bar = bars[-1]
        exit_price = last_bar["payload"]["close"]
        gross_r = self._compute_r(entry_price, exit_price, stop_distance_atr * atr_value, direction)
        net_r = gross_r - (self.cost_model.round_trip_cost_bps() / 10000.0) * entry_price / (stop_distance_atr * atr_value)
        return self._write(snapshot_id, strategy_id, direction, entry_time, entry_price,
                            stop_price, target_price, exit_price, last_bar["time"],
                            'timeout', len(bars), gross_r, net_r, False)
    
    def _compute_r(self, entry, exit_price, risk_amount, direction):
        if risk_amount == 0:
            return 0.0
        if direction == 'LONG':
            return (exit_price - entry) / risk_amount
        else:
            return (entry - exit_price) / risk_amount
    
    def _invalid(self, snapshot_id, strategy_id, direction, reason):
        return {"valid": 0, "invalid_reason": reason, "direction": direction}
    
    def _write(self, snapshot_id, strategy_id, direction, entry_time, entry_price,
               stop_price, target_price, exit_price, exit_time, exit_reason,
               bars_held, gross_r, net_r, ambiguous):
        cursor = self.db.conn.cursor()
        cursor.execute("""
        INSERT OR IGNORE INTO simulated_trades (
            snapshot_id, cost_model_ver, sim_ver, strategy_id, direction,
            entry_utc, entry_price, exit_utc, exit_price, stop_price, target_price,
            exit_reason, bars_held, gross_pnl_r, net_pnl_r, ambiguous_exit,
            valid, created_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
        """, (snapshot_id, self.cost_model.version, self.SIM_VER, strategy_id, direction,
              entry_time, entry_price, exit_time, exit_price, stop_price, target_price,
              exit_reason, bars_held, round(gross_r, 4), round(net_r, 4),
              1 if ambiguous else 0, datetime.now(timezone.utc).isoformat()))
        self.db.conn.commit()
        return {
            "valid": 1, "gross_pnl_r": gross_r, "net_pnl_r": net_r,
            "exit_reason": exit_reason, "ambiguous_exit": ambiguous,
            "entry_price": entry_price, "exit_price": exit_price,
            "direction": direction, "bars_held": bars_held,
        }
