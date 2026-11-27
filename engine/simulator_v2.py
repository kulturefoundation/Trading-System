import json
from datetime import datetime, timezone
from decimal import Decimal


class CostModel:
    def __init__(self, version="1.0", entry_slip_bps=1.5, exit_slip_bps=1.5,
                 stop_slip_bps=4.0, taker_fee_bps=5.0, maker_fee_bps=2.0):
        self.version = version
        self.entry_slip_bps = entry_slip_bps
        self.exit_slip_bps = exit_slip_bps
        self.stop_slip_bps = stop_slip_bps
        self.taker_fee_bps = taker_fee_bps
        self.maker_fee_bps = maker_fee_bps


class DuplicateTradeError(Exception):
    pass


class SimulatorV2:
    SIM_VER = "2.0"

    def __init__(self, db, journal, symbol, cost_model, funding_events=None,
                 funding_status="excluded"):
        self.db = db
        self.journal = journal
        self.symbol = symbol
        self.cost_model = cost_model
        self.funding_events = funding_events or []
        self.funding_status = funding_status
        self._ensure_table()

    def _ensure_table(self):
        cursor = self.db.conn.cursor()
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS simulated_trades_v2 (
            sim_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            strategy_config_ver TEXT NOT NULL,
            direction TEXT NOT NULL,
            entry_snapshot_id INTEGER NOT NULL,
            entry_signal_time_utc TEXT NOT NULL,
            entry_decision_time_utc TEXT NOT NULL,
            entry_utc TEXT NOT NULL,
            entry_raw_price REAL NOT NULL,
            entry_fill_price REAL NOT NULL,
            quantity REAL NOT NULL,
            contract_multiplier REAL NOT NULL DEFAULT 1.0,
            stop_price REAL NOT NULL,
            initial_risk_price REAL NOT NULL,
            exit_decision_time_utc TEXT,
            exit_signal_time_utc TEXT,
            exit_utc TEXT,
            exit_raw_price REAL,
            exit_fill_price REAL,
            exit_reason TEXT,
            bars_held INTEGER,
            entry_fee REAL,
            exit_fee REAL,
            total_fees REAL,
            funding REAL,
            funding_status TEXT,
            gross_pnl REAL,
            net_pnl REAL,
            gross_r REAL,
            net_r REAL,
            net_r_excl_funding REAL,
            ambiguous_exit INTEGER DEFAULT 0,
            exit_policy_ver TEXT,
            cost_model_ver TEXT,
            sim_ver TEXT,
            created_at_utc TEXT NOT NULL,
            UNIQUE(run_id, symbol, strategy_id, entry_snapshot_id, exit_policy_ver, sim_ver)
        )
        """)
        self.db.conn.commit()

    def _apply_slip(self, price, side, bps):
        mult = Decimal('1') + Decimal(str(bps)) / Decimal('10000') if side == 'buy' \
               else Decimal('1') - Decimal(str(bps)) / Decimal('10000')
        return float(Decimal(str(price)) * mult)

    def _find_exit(self, entry_signal_seq, direction, entry_fill_price,
                   stop_price, entry_decision_time_utc, exit_policy, sign_stream,
                   max_seq=None):
        """
        Walk forward from entry_signal_seq (bounded by seq <= max_seq when set).
        Sign detection uses sign_stream dict {seq: {"sign": int, "valid": bool, "reason": str}}
        built from decision_snapshots.features_json (f2).
        Never reads EMA from journal payloads.
        """
        cursor = self.journal.conn.cursor()
        if max_seq is not None:
            cursor.execute("""
                SELECT seq, event_time_utc, payload_json, received_utc
                FROM event_journal
                WHERE symbol=? AND event_type='BAR_CLOSE' AND seq > ? AND seq <= ?
                ORDER BY seq ASC LIMIT ?
            """, (self.symbol, entry_signal_seq, max_seq, exit_policy["max_bars"] + 2))
        else:
            cursor.execute("""
                SELECT seq, event_time_utc, payload_json, received_utc
                FROM event_journal
                WHERE symbol=? AND event_type='BAR_CLOSE' AND seq > ?
                ORDER BY seq ASC LIMIT ?
            """, (self.symbol, entry_signal_seq, exit_policy["max_bars"] + 2))
        future_bars = [{
            "seq": r[0], "event_time_utc": r[1],
            "payload": json.loads(r[2]), "received_utc": r[3]
        } for r in cursor.fetchall()]

        if len(future_bars) < 2:
            return None

        # === ENTRY-BAR STOP CHECK (bars_held=1) ===
        # Entry bar is future_bars[0] (bar index 0 of the hold).
        # Check for stop BEFORE sign seeding.
        entry_bar = future_bars[0]
        entry_high = entry_bar["payload"]["high"]
        entry_low = entry_bar["payload"]["low"]
        entry_open = entry_bar["payload"]["open"]

        entry_stop_hit = False
        entry_stop_raw = None
        if direction == "LONG":
            if entry_open <= stop_price:
                entry_stop_hit = True
                entry_stop_raw = entry_open
            elif entry_low <= stop_price:
                entry_stop_hit = True
                entry_stop_raw = stop_price
        else:
            if entry_open >= stop_price:
                entry_stop_hit = True
                entry_stop_raw = entry_open
            elif entry_high >= stop_price:
                entry_stop_hit = True
                entry_stop_raw = stop_price

        if entry_stop_hit:
            entry_stop_time = entry_bar["event_time_utc"]
            return {
                "exit_decision_time_utc": entry_stop_time,
                "exit_signal_time_utc": entry_stop_time,
                "exit_utc": entry_stop_time,
                "exit_raw_price": entry_stop_raw,
                "exit_reason": "stop",
                "bars_held": 1,
                "ambiguous": False,
            }

        # === SEED SIGN FROM SIGN_STREAM ===
        # Prefer entry_signal_seq (the signal bar) so a 1-bar whipsaw on entry_bar
        # does not mask the initial cross sign; fall back to entry_bar_seq if missing.
        entry_bar_seq = entry_bar["seq"]
        prev_sign = None
        if entry_signal_seq in sign_stream and sign_stream[entry_signal_seq]["valid"]:
            prev_sign = sign_stream[entry_signal_seq]["sign"]
        if prev_sign is None and entry_bar_seq in sign_stream and sign_stream[entry_bar_seq]["valid"]:
            prev_sign = sign_stream[entry_bar_seq]["sign"]

        if prev_sign is None:
            # Cannot determine starting sign → cannot detect cross → inconclusive
            return None

        # === WALK future_bars[1:] (bar index 1 onwards) ===
        # Note: bars_held is i+1 because future_bars[0] is bar 1 of the hold.
        for i, bar in enumerate(future_bars[1:], start=1):
            decision_time = bar["event_time_utc"]
            bar_seq = bar["seq"]

            high = bar["payload"]["high"]
            low = bar["payload"]["low"]
            open_p = bar["payload"]["open"]

            # Stop check (intrabar)
            stop_hit = False
            stop_raw = None
            if direction == "LONG":
                if open_p <= stop_price:
                    stop_hit, stop_raw = True, open_p
                elif low <= stop_price:
                    stop_hit, stop_raw = True, stop_price
            else:
                if open_p >= stop_price:
                    stop_hit, stop_raw = True, open_p
                elif high >= stop_price:
                    stop_hit, stop_raw = True, stop_price

            # Sign-based opposite cross detection
            current_sign = None
            if bar_seq in sign_stream and sign_stream[bar_seq]["valid"]:
                current_sign = sign_stream[bar_seq]["sign"]

            opposite_cross = False
            if current_sign is not None and prev_sign is not None:
                if direction == "LONG" and prev_sign >= 0 and current_sign < 0:
                    opposite_cross = True
                elif direction == "SHORT" and prev_sign <= 0 and current_sign > 0:
                    opposite_cross = True
                if current_sign != 0:
                    prev_sign = current_sign

            # Stop wins same-bar conflict
            if stop_hit:
                return {
                    "exit_decision_time_utc": decision_time,
                    "exit_signal_time_utc": decision_time,
                    "exit_utc": bar["event_time_utc"],
                    "exit_raw_price": stop_raw,
                    "exit_reason": "stop_ambiguous" if opposite_cross else "stop",
                    "bars_held": i + 1,
                    "ambiguous": opposite_cross,
                }

            # Opposite cross: exit at next bar's open
            if opposite_cross:
                next_idx = i + 1
                if next_idx < len(future_bars):
                    next_bar = future_bars[next_idx]
                    return {
                        "exit_decision_time_utc": decision_time,
                        "exit_signal_time_utc": decision_time,
                        "exit_utc": next_bar["event_time_utc"],
                        "exit_raw_price": next_bar["payload"]["open"],
                        "exit_reason": "opposite_cross",
                        "bars_held": i + 1,
                        "ambiguous": False,
                    }
                return {
                    "exit_decision_time_utc": decision_time,
                    "exit_signal_time_utc": decision_time,
                    "exit_utc": bar["event_time_utc"],
                    "exit_raw_price": bar["payload"]["close"],
                    "exit_reason": "opposite_cross_last_bar",
                    "bars_held": i + 1,
                    "ambiguous": False,
                }

            # Convention B timeout: exit at open of entry_seq + max_bars.
            # Bar indices: future_bars[0] = bar 1 (entry). future_bars[k] = bar k+1.
            # Timeout fires when we've walked max_bars - 1 bars (i = max_bars - 1),
            # executing at the open of the NEXT bar (future_bars[i+1] = future_bars[max_bars]).
            if i == exit_policy["max_bars"] - 1:
                timeout_idx = i + 1
                if timeout_idx < len(future_bars):
                    timeout_bar = future_bars[timeout_idx]
                    return {
                        "exit_decision_time_utc": decision_time,
                        "exit_signal_time_utc": decision_time,
                        "exit_utc": timeout_bar["event_time_utc"],
                        "exit_raw_price": timeout_bar["payload"]["open"],
                        "exit_reason": "max_bars",
                        "bars_held": exit_policy["max_bars"],
                        "ambiguous": False,
                    }
                return None

        return None

    def simulate(self, run_id, snapshot_id, strategy_id, strategy_config_ver,
                 direction, entry_signal_time_utc, entry_signal_seq,
                 entry_decision_time_utc, atr_value, stop_atr_mult,
                 sign_stream, quantity=1.0, contract_multiplier=1.0,
                 exit_policy=None, max_seq=None):
        if contract_multiplier != 1.0:
            raise ValueError(f"Unsupported contract_multiplier={contract_multiplier}")

        policy = exit_policy or {
            "primary": "opposite_ema_cross", "stop_loss": "atr_based",
            "max_bars": 500, "same_bar_conflict": "stop_first",
            "execution_timing": "next_bar_open_for_cross_intrabar_for_stop",
        }
        policy_json = json.dumps(policy, sort_keys=True)

        cursor = self.db.conn.cursor()
        cursor.execute("""
            SELECT sim_id FROM simulated_trades_v2
            WHERE run_id=? AND symbol=? AND strategy_id=?
              AND entry_snapshot_id=? AND exit_policy_ver=? AND sim_ver=?
        """, (run_id, self.symbol, strategy_id, snapshot_id, policy_json, self.SIM_VER))
        if cursor.fetchone():
            raise DuplicateTradeError(
                f"Trade already exists: run_id={run_id}, snapshot={snapshot_id}"
            )

        if max_seq is not None and entry_signal_seq >= max_seq:
            return None

        cursor = self.journal.conn.cursor()
        cursor.execute("""
            SELECT seq, event_time_utc, payload_json
            FROM event_journal
            WHERE symbol=? AND event_type='BAR_CLOSE' AND seq > ?
            ORDER BY seq ASC LIMIT 1
        """, (self.symbol, entry_signal_seq))
        entry_row = cursor.fetchone()
        if not entry_row:
            return None

        _, entry_utc, entry_payload_json = entry_row
        entry_payload = json.loads(entry_payload_json)
        entry_raw = entry_payload["open"]
        entry_fill = self._apply_slip(entry_raw, "buy" if direction == "LONG" else "sell",
                                       self.cost_model.entry_slip_bps)

        if direction == "LONG":
            stop_price = entry_fill - (stop_atr_mult * atr_value)
        else:
            stop_price = entry_fill + (stop_atr_mult * atr_value)
        initial_risk_price = abs(entry_fill - stop_price)
        if initial_risk_price == 0:
            return None

        exit_info = self._find_exit(entry_signal_seq, direction, entry_fill,
                                     stop_price, entry_decision_time_utc, policy,
                                     sign_stream, max_seq=max_seq)
        if not exit_info:
            return None

        if exit_info["exit_reason"] in ("stop", "stop_ambiguous"):
            exit_slip_bps = self.cost_model.stop_slip_bps
        else:
            exit_slip_bps = self.cost_model.exit_slip_bps
        exit_fill = self._apply_slip(exit_info["exit_raw_price"],
                                      "sell" if direction == "LONG" else "buy",
                                      exit_slip_bps)

        notional_entry = entry_fill * quantity * contract_multiplier
        notional_exit = exit_fill * quantity * contract_multiplier
        entry_fee = notional_entry * (self.cost_model.taker_fee_bps / 10000.0)
        exit_fee = notional_exit * (self.cost_model.taker_fee_bps / 10000.0)
        total_fees = entry_fee + exit_fee

        if direction == "LONG":
            gross_pnl = (exit_fill - entry_fill) * quantity * contract_multiplier
        else:
            gross_pnl = (entry_fill - exit_fill) * quantity * contract_multiplier
        net_pnl = gross_pnl - total_fees
        gross_r = gross_pnl / (initial_risk_price * quantity * contract_multiplier) if initial_risk_price > 0 else 0
        net_r = net_pnl / (initial_risk_price * quantity * contract_multiplier) if initial_risk_price > 0 else 0

        try:
            cursor = self.db.conn.cursor()
            cursor.execute("""
            INSERT INTO simulated_trades_v2 (
                run_id, symbol, strategy_id, strategy_config_ver, direction,
                entry_snapshot_id, entry_signal_time_utc, entry_decision_time_utc,
                entry_utc, entry_raw_price, entry_fill_price, quantity, contract_multiplier,
                stop_price, initial_risk_price,
                exit_decision_time_utc, exit_signal_time_utc, exit_utc,
                exit_raw_price, exit_fill_price, exit_reason, bars_held,
                entry_fee, exit_fee, total_fees, funding, funding_status,
                gross_pnl, net_pnl, gross_r, net_r, net_r_excl_funding,
                ambiguous_exit, exit_policy_ver, cost_model_ver, sim_ver, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                run_id, self.symbol, strategy_id, strategy_config_ver, direction,
                snapshot_id, entry_signal_time_utc, entry_decision_time_utc,
                entry_utc, entry_raw, entry_fill, quantity, contract_multiplier,
                stop_price, initial_risk_price,
                exit_info["exit_decision_time_utc"], exit_info["exit_signal_time_utc"],
                exit_info["exit_utc"], exit_info["exit_raw_price"], exit_fill,
                exit_info["exit_reason"], exit_info["bars_held"],
                entry_fee, exit_fee, total_fees, 0.0, self.funding_status,
                gross_pnl, net_pnl, gross_r, net_r, net_r,
                1 if exit_info["ambiguous"] else 0,
                policy_json, self.cost_model.version, self.SIM_VER,
                datetime.now(timezone.utc).isoformat(),
            ))
            self.db.conn.commit()
        except Exception as e:
            raise DuplicateTradeError(f"Insert failed: {e}")

        return {
            "valid": 1, "direction": direction,
            "entry_fill": entry_fill, "exit_fill": exit_fill,
            "exit_reason": exit_info["exit_reason"],
            "bars_held": exit_info["bars_held"],
            "gross_pnl": gross_pnl, "net_pnl": net_pnl,
            "gross_r": gross_r, "net_r": net_r,
            "ambiguous": exit_info["ambiguous"],
        }
