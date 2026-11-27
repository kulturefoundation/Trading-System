"""
Baseline Runner: EMA + coin-flip + buy-and-hold.
Holdout is sealed with a hard assertion.
"""
import os
import json
import time
import hashlib
import random
import sqlite3
from datetime import datetime, timezone, timedelta
from engine.journal import EventJournal
from engine.database import TradingDatabase
from engine.configs import ConfigRegistry
from engine.baselines import EMABaseline
from engine.simulator import Simulator, CostModel


# ============================================
# HOLDOUT SEAL - hard assertion
# ============================================
HOLDOUT_START_UTC = "2025-11-01T00:00:00+00:00"  # last ~1 year sealed


def assert_not_in_holdout(as_of_utc):
    """Hard fail if we touch a sealed snapshot."""
    if as_of_utc >= HOLDOUT_START_UTC:
        raise AssertionError(
            f"HOLDOUT VIOLATION: tried to read snapshot at {as_of_utc}. "
            f"Holdout starts at {HOLDOUT_START_UTC}."
        )


# ============================================
# DEV PERIOD SNAPSHOTS
# ============================================
def get_dev_snapshots(db):
    """Load all snapshots strictly before holdout start."""
    cursor = db.conn.cursor()
    cursor.execute("""
        SELECT snapshot_id, symbol, as_of_utc, journal_seq_cutoff, features_json, features_hash
        FROM decision_snapshots
        WHERE as_of_utc < ?
        ORDER BY journal_seq_cutoff ASC
    """, (HOLDOUT_START_UTC,))
    rows = cursor.fetchall()
    result = []
    for r in rows:
        result.append({
            "snapshot_id": r[0],
            "symbol": r[1],
            "as_of_utc": r[2],
            "seq": r[3],
            "features": json.loads(r[4]),
            "features_hash": r[5],
        })
    return result


# ============================================
# REGISTER HOLDOUT CONFIG
# ============================================
def register_holdout(db):
    registry = ConfigRegistry(db)
    config = {
        "holdout_start_utc": HOLDOUT_START_UTC,
        "rationale": "final ~1 year sealed until baselines are final",
        "sealed_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        registry.freeze("holdout_split", "1.0", config)
        print(f"Holdout registered: sealed from {HOLDOUT_START_UTC}")
    except ValueError:
        print(f"Holdout already frozen at {HOLDOUT_START_UTC}")


# ============================================
# EMA BASELINE RUN
# ============================================
def run_ema(db, journal, snapshots):
    """Run EMA baseline over dev-period snapshots. Returns stats + trade list."""
    ema = EMABaseline()
    ema.reset()
    registry = ConfigRegistry(db)
    ema_config = ema.config_hash_inputs()
    registry.freeze(ema.CONFIG_ID, ema.CONFIG_VER, ema_config)
    
    cost_model = CostModel(version="1.0", entry_slip_bps=1.5,
                           stop_slip_bps=4.0, target_slip_bps=0.0,
                           taker_fee_bps=5.0)
    sim = Simulator(db, journal, cost_model)
    sim.SIM_VER = "ema_v1"
    
    decisions = {"WAIT": 0, "HOLD": 0, "ENTER_LONG": 0, "ENTER_SHORT": 0, "EXIT": 0}
    trades = []
    open_position = None  # {direction, entry_seq, entry_time, entry_atr}
    
    # Track cross times for empirical distributions
    cross_times = []  # seq of each cross (LONG or SHORT entry decision)
    flat_gaps = []    # bars between exit and next entry
    last_exit_seq = None
    
    for snap in snapshots:
        assert_not_in_holdout(snap["as_of_utc"])
        
        decision = ema.evaluate(snap["features"])
        
        # Record decision type
        if decision["action"] == "WAIT":
            decisions["WAIT"] += 1
            continue
        elif decision["action"] == "HOLD":
            decisions["HOLD"] += 1
            continue
        
        if decision["action"] == "ENTER":
            direction = decision["direction"]
            decisions["ENTER_LONG" if direction == "LONG" else "ENTER_SHORT"] += 1
            
            # If we have an open position, close it first (reversal)
            if open_position is not None:
                # Simulate the previous position's exit
                result = sim.simulate(
                    snapshot_id=open_position["snapshot_id"],
                    strategy_id=ema.CONFIG_ID,
                    direction=open_position["direction"],
                    entry_bar_time=open_position["entry_time"],
                    stop_distance_atr=open_position["stop_mult"],
                    target_distance_atr=999.0,
                    atr_value=open_position["atr"],
                    max_bars=500,
                )
                if result.get("valid") == 1:
                    trades.append(result)
                last_exit_seq = snap["seq"]
            
            # Open the new position
            atr = snap["features"].get("atr_14", {}).get("value")
            if atr is None or atr <= 0:
                decisions["WAIT"] += 1
                open_position = None
                continue
            
            if last_exit_seq is not None:
                flat_gaps.append(snap["seq"] - last_exit_seq)
                last_exit_seq = None
            
            cross_times.append(snap["seq"])
            open_position = {
                "direction": direction,
                "snapshot_id": snap["snapshot_id"],
                "entry_time": snap["as_of_utc"],
                "entry_seq": snap["seq"],
                "stop_mult": decision["stop_atr_mult"],
                "atr": atr,
            }
    
    # Close any position still open at end of dev period
    if open_position is not None:
        result = sim.simulate(
            snapshot_id=open_position["snapshot_id"],
            strategy_id=ema.CONFIG_ID,
            direction=open_position["direction"],
            entry_bar_time=open_position["entry_time"],
            stop_distance_atr=open_position["stop_mult"],
            target_distance_atr=999.0,
            atr_value=open_position["atr"],
            max_bars=500,
        )
        if result.get("valid") == 1:
            trades.append(result)
    
    # Compute stats
    stats = {
        "total_snapshots": len(snapshots),
        "decisions": decisions,
        "total_decisions": sum(decisions.values()),
        "trade_count": len(trades),
        "wins": sum(1 for t in trades if t["net_pnl_r"] > 0),
        "losses": sum(1 for t in trades if t["net_pnl_r"] <= 0),
        "avg_gross_r": sum(t["gross_pnl_r"] for t in trades) / len(trades) if trades else 0,
        "avg_net_r": sum(t["net_pnl_r"] for t in trades) / len(trades) if trades else 0,
        "sum_net_r": sum(t["net_pnl_r"] for t in trades),
        "ambiguous_count": sum(1 for t in trades if t["ambiguous_exit"]),
        "long_count": sum(1 for t in trades if t["direction"] == "LONG"),
        "short_count": sum(1 for t in trades if t["direction"] == "SHORT"),
        "cross_intervals": [
            cross_times[i] - cross_times[i-1]
            for i in range(1, len(cross_times))
        ],
        "flat_gaps": flat_gaps,
        "long_fraction": (sum(1 for t in trades if t["direction"] == "LONG") / len(trades)) if trades else 0.5,
        "trades": trades,
    }
    
    return stats


# ============================================
# FREEZE COIN-FLIP CONFIG
# ============================================
def freeze_coinflip_config(db, ema_stats):
    """Freeze empirical distributions from EMA run before any seed runs."""
    registry = ConfigRegistry(db)
    
    # Empirical distributions
    cross_intervals = ema_stats["cross_intervals"]
    flat_gaps = ema_stats["flat_gaps"]
    long_fraction = ema_stats["long_fraction"]
    
    if not cross_intervals:
        raise ValueError("No cross intervals from EMA run - cannot freeze coin-flip")
    if not flat_gaps:
        flat_gaps = [cross_intervals[0]]  # fallback
    
    coinflip_config = {
        "config_id": "coin_flip_matched",
        "config_ver": "1.0",
        "source_ema_config_id": EMABaseline.CONFIG_ID,
        "source_ema_config_ver": EMABaseline.CONFIG_VER,
        "cross_intervals_empirical": cross_intervals,
        "flat_gaps_empirical": flat_gaps,
        "long_fraction": long_fraction,
        "stop_atr_mult": 1.5,
        "no_target": True,
        "positioning": "one_position_at_a_time",
        "frozen_at": datetime.now(timezone.utc).isoformat(),
    }
    
    try:
        h = registry.freeze("coin_flip_matched", "1.0", coinflip_config)
        print(f"Coin-flip config frozen. Hash: {h[:16]}...")
        print(f"  cross_intervals: {len(cross_intervals)} samples, mean={sum(cross_intervals)/len(cross_intervals):.1f}")
        print(f"  flat_gaps: {len(flat_gaps)} samples, mean={sum(flat_gaps)/len(flat_gaps):.1f}")
        print(f"  long_fraction: {long_fraction:.3f}")
        return coinflip_config
    except ValueError as e:
        print(f"Config already frozen: {e}")
        return None


# ============================================
# MAIN
# ============================================
if __name__ == "__main__":
    print("=" * 60)
    print("BASELINE RUNNER - DEVELOPMENT PERIOD ONLY")
    print(f"Holdout sealed from: {HOLDOUT_START_UTC}")
    print("=" * 60)
    
    db = TradingDatabase("test_desk.db")
    journal = EventJournal("journal.db")
    
    # 1. Register holdout
    register_holdout(db)
    
    # 2. Load dev-period snapshots
    snapshots = get_dev_snapshots(db)
    print(f"\nLoaded {len(snapshots)} development-period snapshots")
    
    # 3. Run EMA baseline
    print("\nRunning EMA baseline...")
    t0 = time.time()
    ema_stats = run_ema(db, journal, snapshots)
    t1 = time.time()
    
    # 4. Report EMA results
    print("\n" + "=" * 60)
    print("EMA BASELINE RESULTS (dev period)")
    print("=" * 60)
    print(f"Total snapshots: {ema_stats['total_snapshots']}")
    print(f"Total decisions: {ema_stats['total_decisions']}")
    print(f"  WAIT:  {ema_stats['decisions']['WAIT']}")
    print(f"  HOLD:  {ema_stats['decisions']['HOLD']}")
    print(f"  ENTER_LONG:  {ema_stats['decisions']['ENTER_LONG']}")
    print(f"  ENTER_SHORT: {ema_stats['decisions']['ENTER_SHORT']}")
    print(f"\nTrade count: {ema_stats['trade_count']}")
    print(f"  Wins: {ema_stats['wins']}")
    print(f"  Losses: {ema_stats['losses']}")
    if ema_stats['trade_count'] > 0:
        print(f"  Win rate: {ema_stats['wins']/ema_stats['trade_count']*100:.1f}%")
    print(f"\nAvg gross R: {ema_stats['avg_gross_r']:.4f}")
    print(f"Avg net R:   {ema_stats['avg_net_r']:.4f}")
    print(f"Sum net R:   {ema_stats['sum_net_r']:.4f}")
    print(f"Ambiguous exits: {ema_stats['ambiguous_count']}")
    print(f"\nLong/Short: {ema_stats['long_count']}/{ema_stats['short_count']}")
    print(f"Run time: {t1-t0:.1f}s")
    
    # 5. Freeze coin-flip config with empirical distributions
    print("\n" + "=" * 60)
    print("FREEZING COIN-FLIP CONFIG")
    print("=" * 60)
    freeze_coinflip_config(db, ema_stats)
    
    # 6. Save EMA trade list for later analysis
    with open("outputs/ema_trades_dev.json", "w") as f:
        json.dump(ema_stats["trades"], f, indent=2)
    print(f"\nEMA trades saved to outputs/ema_trades_dev.json")
    
    journal.close()
    db.conn.close()
    print("\n" + "=" * 60)
    print("DONE")
    print("=" * 60)
