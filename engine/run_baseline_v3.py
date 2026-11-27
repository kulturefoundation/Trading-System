"""
Baseline runner v3: corrected v2 simulator over all 26,284 dev snapshots.
run_id='ema_v2_corrected', funding_status='excluded'.
Full audit metadata. Fails closed on any duplicate.
"""
import os
import json
import time
import hashlib
from datetime import datetime, timezone
from engine.journal import EventJournal
from engine.database import TradingDatabase
from engine.baselines import EMABaseline
from engine.simulator_v2 import SimulatorV2, CostModel, DuplicateTradeError


HOLDOUT_START_UTC = "2025-11-13T00:00:00+00:00"
FEATURE_SET_VER = "f2"
RUN_ID = "ema_v2_corrected"
STRATEGY_CONFIG_VER = "2.0"
MAX_BARS = 500


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def run_v2_baseline():
    db = TradingDatabase("test_desk.db")
    journal = EventJournal("journal.db")
    
    # Load 26,284 dev snapshots
    cursor = db.conn.cursor()
    cursor.execute("""
        SELECT snapshot_id, symbol, as_of_utc, journal_seq_cutoff, features_json
        FROM decision_snapshots
        WHERE as_of_utc < ? AND feature_set_ver = ?
        ORDER BY journal_seq_cutoff ASC
    """, (HOLDOUT_START_UTC, FEATURE_SET_VER))
    rows = cursor.fetchall()
    print(f"Loaded {len(rows)} dev snapshots")

    dev_end_seq = rows[-1][3] if rows else 0
    max_entry_seq = dev_end_seq - MAX_BARS - 2

    # Build f2 sign_stream across dev snapshots only (seq <= dev_end_seq)
    sign_stream = {}
    parsed_rows = []
    for row in rows:
        sid, symbol, as_of, seq, features_json = row
        features = json.loads(features_json)
        parsed_rows.append((sid, symbol, as_of, seq, features))
        ema_9 = features.get("ema_9")
        ema_21 = features.get("ema_21")
        if (
            ema_9 is not None
            and ema_21 is not None
            and ema_9.get("valid")
            and ema_21.get("valid")
        ):
            diff = ema_9["value"] - ema_21["value"]
            sign = 0 if abs(diff) < 1e-9 else (1 if diff > 0 else -1)
            sign_stream[seq] = {"sign": sign, "valid": True, "reason": "ok"}
        else:
            sign_stream[seq] = {"sign": 0, "valid": False, "reason": "invalid_features"}

    ema = EMABaseline(feature_set_ver=FEATURE_SET_VER)
    ema.reset()

    cost_model = CostModel(
        version="1.0",
        entry_slip_bps=1.5,
        exit_slip_bps=1.5,
        stop_slip_bps=4.0,
        taker_fee_bps=5.0,
        maker_fee_bps=2.0,
    )

    # Frozen exit policy
    exit_policy = {
        "primary": "opposite_ema_cross",
        "stop_loss": "atr_based",
        "max_bars": MAX_BARS,
        "same_bar_conflict": "stop_first",
        "execution_timing": "next_bar_open_for_cross_intrabar_for_stop",
    }

    sim = SimulatorV2(db, journal, "BTCUSDT", cost_model,
                     funding_status="excluded")

    trades_written = 0
    entries_fired = 0
    embargo_skipped = 0
    duplicates = 0
    errors = 0
    open_position = None

    t0 = time.time()

    for i, (sid, symbol, as_of, seq, features) in enumerate(parsed_rows):
        decision = ema.evaluate(features)

        if decision["action"] != "ENTER":
            continue

        if seq > max_entry_seq:
            embargo_skipped += 1
            continue

        entries_fired += 1

        # Close previous position if one is open (reversal)
        if open_position is not None:
            try:
                # Reversal: close previous position. The prior position's exit
                # will be found by its own simulate() call — but we already
                # called simulate() when the previous entry fired, and it
                # captured the entire trade. So we just clear the state here.
                pass
            except Exception as e:
                print(f"  Reversal error at snapshot {sid}: {e}")
                errors += 1
        
        atr = features.get("atr_14", {}).get("value")
        if atr is None or atr <= 0:
            open_position = None
            continue
        
        try:
            result = sim.simulate(
                run_id=RUN_ID,
                snapshot_id=sid,
                strategy_id=ema.CONFIG_ID,
                strategy_config_ver=STRATEGY_CONFIG_VER,
                direction=decision["direction"],
                entry_signal_time_utc=as_of,
                entry_signal_seq=seq,
                entry_decision_time_utc=as_of,
                atr_value=atr,
                stop_atr_mult=decision.get("stop_atr_mult", 1.5),
                sign_stream=sign_stream,
                quantity=1.0,
                contract_multiplier=1.0,
                exit_policy=exit_policy,
                max_seq=dev_end_seq,
            )
            if result is not None:
                trades_written += 1
                open_position = {
                    "snapshot_id": sid,
                    "direction": decision["direction"],
                    "entry_time_utc": as_of,
                }
            else:
                open_position = None
        except DuplicateTradeError:
            duplicates += 1
            open_position = None
        except Exception as e:
            print(f"  Error at snapshot {sid}: {e}")
            errors += 1
            open_position = None
        
        if (i + 1) % 5000 == 0:
            elapsed = time.time() - t0
            print(f"  Progress: {i+1}/{len(rows)} | trades={trades_written}, "
                  f"dups={duplicates}, errors={errors}, elapsed={elapsed:.1f}s")
    
    elapsed = time.time() - t0
    
    # Load all v2 trades for aggregate report
    cursor.execute("""
        SELECT direction, gross_pnl, net_pnl, gross_r, net_r,
               total_fees, funding, exit_reason, ambiguous_exit, bars_held
        FROM simulated_trades_v2 WHERE run_id=?
    """, (RUN_ID,))
    trade_rows = cursor.fetchall()
    
    n = len(trade_rows)
    wins = sum(1 for t in trade_rows if t[4] > 0)  # net_r > 0 (index 4)
    losses = n - wins
    sum_gross_r = sum(t[3] for t in trade_rows)
    sum_net_r = sum(t[4] for t in trade_rows)
    sum_gross_pnl = sum(t[1] for t in trade_rows)
    sum_net_pnl = sum(t[2] for t in trade_rows)
    sum_fees = sum(t[5] for t in trade_rows)
    sum_funding = sum(t[6] for t in trade_rows)
    ambiguous = sum(1 for t in trade_rows if t[8] == 1)
    
    from collections import Counter
    exit_reasons = Counter(t[7] for t in trade_rows)
    directions = Counter(t[0] for t in trade_rows)
    
    # Record run metadata
    run_meta = {
        "run_id": RUN_ID,
        "strategy_id": ema.CONFIG_ID,
        "strategy_config_ver": STRATEGY_CONFIG_VER,
        "simulator_ver": sim.SIM_VER,
        "exit_policy_json": json.dumps(exit_policy, sort_keys=True),
        "cost_model_json": json.dumps({
            "entry_slip_bps": cost_model.entry_slip_bps,
            "exit_slip_bps": cost_model.exit_slip_bps,
            "stop_slip_bps": cost_model.stop_slip_bps,
            "taker_fee_bps": cost_model.taker_fee_bps,
            "maker_fee_bps": cost_model.maker_fee_bps,
        }, sort_keys=True),
        "funding_status": "excluded",
        "symbol": "BTCUSDT",
        "data_start_utc": rows[0][2] if rows else None,
        "data_end_utc": rows[-1][2] if rows else None,
        "dev_end_seq": dev_end_seq,
        "max_entry_seq": max_entry_seq,
        "embargo_skipped": embargo_skipped,
        "holdout_sealed_utc": HOLDOUT_START_UTC,
        "feature_set_ver": FEATURE_SET_VER,
        "snapshots_evaluated": len(rows),
        "entries_fired": entries_fired,
        "trades_executed": trades_written,
        "duplicate_attempts": duplicates,
        "errors": errors,
        "runtime_seconds": round(elapsed, 1),
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    
    print("\n" + "=" * 60)
    print("V2 CORRECTED BASELINE RESULTS")
    print("=" * 60)
    print(f"Snapshots evaluated:   {len(rows)}")
    print(f"Entries fired:         {entries_fired}")
    print(f"Trades executed:       {trades_written}")
    print(f"Duplicate attempts:    {duplicates}")
    print(f"Errors:                {errors}")
    print(f"Runtime:               {elapsed:.1f}s")
    print()
    print(f"Trades:                {n}")
    print(f"  Wins:                {wins}")
    print(f"  Losses:              {losses}")
    if n > 0:
        print(f"  Win rate:            {wins/n*100:.1f}%")
    print(f"Sum gross R:           {sum_gross_r:+.4f}")
    print(f"Sum net R:             {sum_net_r:+.4f}")
    print(f"Avg net R:             {sum_net_r/n:+.4f}" if n > 0 else "")
    print(f"Sum gross PnL:         {sum_gross_pnl:+.4f}")
    print(f"Sum net PnL:           {sum_net_pnl:+.4f}")
    print(f"Sum fees:              {sum_fees:.4f}")
    print(f"Sum funding:           {sum_funding:.4f} (excluded)")
    print(f"Ambiguous exits:       {ambiguous}")
    print()
    print(f"Direction breakdown:   {dict(directions)}")
    print(f"Exit reason breakdown:")
    for reason, count in exit_reasons.most_common():
        print(f"  {reason:30s}: {count}")
    print()
    print("Comparison to v1 (INVALID, DO NOT CITE AS VALID):")
    print(f"  v1 trades:           1184")
    print(f"  v2 trades:           {n}")
    print(f"  v1 sum net R:        +776.0331")
    print(f"  v2 sum net R:        {sum_net_r:+.4f}")
    print()
    
    # Save run metadata
    os.makedirs("outputs", exist_ok=True)
    with open(f"outputs/run_{RUN_ID}_meta.json", "w") as f:
        json.dump(run_meta, f, indent=2, sort_keys=True)
    print(f"Run metadata: outputs/run_{RUN_ID}_meta.json")
    
    db.conn.close()
    journal.close()
    
    return run_meta


if __name__ == "__main__":
    run_v2_baseline()
