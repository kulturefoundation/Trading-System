"""
Baseline Runner v2: f2 snapshots, 365-day holdout, reason-coded decisions,
feature contract check, zero-signal alarm. Config ID v2.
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


HOLDOUT_START_UTC = "2025-11-13T00:00:00+00:00"
FEATURE_SET_VER = "f2"
REQUIRED_FEATURES = ["ema_9", "ema_21", "atr_14", "close"]


def assert_not_in_holdout(as_of_utc):
    if as_of_utc >= HOLDOUT_START_UTC:
        raise AssertionError(f"HOLDOUT VIOLATION: {as_of_utc} >= {HOLDOUT_START_UTC}")


def check_feature_contract(snapshots):
    for snap in snapshots[:100]:
        features = snap["features"]
        missing = [f for f in REQUIRED_FEATURES if f not in features]
        if missing:
            raise AssertionError(f"Feature contract violation: missing {missing}")


def get_dev_snapshots(db):
    cursor = db.conn.cursor()
    cursor.execute("""
        SELECT snapshot_id, symbol, as_of_utc, journal_seq_cutoff, features_json, features_hash
        FROM decision_snapshots
        WHERE as_of_utc < ? AND feature_set_ver = ?
        ORDER BY journal_seq_cutoff ASC
    """, (HOLDOUT_START_UTC, FEATURE_SET_VER))
    return [{
        "snapshot_id": r[0], "symbol": r[1], "as_of_utc": r[2],
        "seq": r[3], "features": json.loads(r[4]), "features_hash": r[5],
    } for r in cursor.fetchall()]


def run_ema(db, journal, snapshots):
    ema = EMABaseline()
    ema.reset()
    registry = ConfigRegistry(db)
    
    ema_config = ema.config_hash_inputs()
    try:
        h = registry.freeze(ema.CONFIG_ID, ema.CONFIG_VER, ema_config)
        print(f"Config {ema.CONFIG_ID} v{ema.CONFIG_VER} frozen. Hash: {h[:16]}...")
    except ValueError as e:
        print(f"Config already frozen: {e}")
        registry.verify(ema.CONFIG_ID, ema_config)
    
    cost_model = CostModel(version="1.0", entry_slip_bps=1.5,
                           stop_slip_bps=4.0, target_slip_bps=0.0,
                           taker_fee_bps=5.0)
    sim = Simulator(db, journal, cost_model)
    sim.SIM_VER = "ema_v2"
    
    decisions = {"warmup": 0, "feature_invalid": 0, "initialized": 0,
                 "hold": 0, "no_signal": 0, "enter_long": 0, "enter_short": 0,
                 "atr_invalid": 0}
    trades = []
    open_position = None
    cross_seqs = []
    flat_gaps = []
    last_exit_seq = None
    
    for snap in snapshots:
        assert_not_in_holdout(snap["as_of_utc"])
        
        decision = ema.evaluate(snap["features"])
        reason = decision.get("reason", "")
        
        if decision["action"] == "WAIT":
            if "warmup" in reason:
                decisions["warmup"] += 1
            elif "insufficient" in reason or "invalid" in reason:
                decisions["feature_invalid"] += 1
            else:
                decisions["feature_invalid"] += 1
            continue
        elif decision["action"] == "HOLD":
            if reason == "initialized":
                decisions["initialized"] += 1
            else:
                decisions["hold"] += 1
            continue
        
        if decision["action"] == "ENTER":
            direction = decision["direction"]
            atr = snap["features"].get("atr_14", {}).get("value")
            
            if atr is None or atr <= 0:
                decisions["atr_invalid"] += 1
                continue
            
            decisions["enter_long" if direction == "LONG" else "enter_short"] += 1
            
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
                last_exit_seq = snap["seq"]
            
            if last_exit_seq is not None:
                flat_gaps.append(snap["seq"] - last_exit_seq)
                last_exit_seq = None
            
            cross_seqs.append(snap["seq"])
            open_position = {
                "direction": direction,
                "snapshot_id": snap["snapshot_id"],
                "entry_time": snap["as_of_utc"],
                "entry_seq": snap["seq"],
                "stop_mult": decision["stop_atr_mult"],
                "atr": atr,
            }
    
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
    
    total_entries = decisions["enter_long"] + decisions["enter_short"]
    if total_entries == 0 and len(snapshots) > 1000:
        raise AssertionError(
            f"ZERO-SIGNAL ALARM: {len(snapshots)} snapshots, 0 entries. "
            f"Decisions: {decisions}"
        )
    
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
        "cross_intervals": [cross_seqs[i] - cross_seqs[i-1] for i in range(1, len(cross_seqs))],
        "flat_gaps": flat_gaps,
        "long_fraction": (sum(1 for t in trades if t["direction"] == "LONG") / len(trades)) if trades else 0.5,
        "trades": trades,
    }
    
    cursor = db.conn.cursor()
    cursor.execute("""
    INSERT INTO baseline_runs 
    (config_id, config_hash, feature_set_ver, window_start_utc, window_end_utc, status, invalid_reason, created_at_utc)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (ema.CONFIG_ID, ema.CONFIG_VER, FEATURE_SET_VER,
          snapshots[0]["as_of_utc"], snapshots[-1]["as_of_utc"],
          "VALID", None, datetime.now(timezone.utc).isoformat()))
    db.conn.commit()
    
    return stats


def freeze_coinflip(db, stats):
    registry = ConfigRegistry(db)
    if not stats["cross_intervals"]:
        raise ValueError("No cross intervals - cannot freeze coin-flip")
    
    config = {
        "config_id": "coin_flip_matched_v2",
        "config_ver": "1.0",
        "source_ema_config": f"{EMABaseline.CONFIG_ID}_v{EMABaseline.CONFIG_VER}",
        "cross_intervals_empirical": stats["cross_intervals"],
        "flat_gaps_empirical": stats["flat_gaps"] or stats["cross_intervals"][:10],
        "long_fraction": stats["long_fraction"],
        "stop_atr_mult": 1.5,
        "no_target": True,
        "frozen_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        h = registry.freeze("coin_flip_matched_v2", "1.0", config)
        print(f"Coin-flip frozen. Hash: {h[:16]}...")
        print(f"  cross_intervals: {len(stats['cross_intervals'])} samples, mean={sum(stats['cross_intervals'])/len(stats['cross_intervals']):.1f}")
        print(f"  flat_gaps: {len(config['flat_gaps_empirical'])} samples")
        print(f"  long_fraction: {stats['long_fraction']:.3f}")
    except ValueError as e:
        print(f"Coin-flip already frozen: {e}")


if __name__ == "__main__":
    print("=" * 60)
    print("BASELINE RUNNER v2 - f2 + 365-DAY HOLDOUT")
    print(f"Holdout from: {HOLDOUT_START_UTC}")
    print("=" * 60)
    
    db = TradingDatabase("test_desk.db")
    journal = EventJournal("journal.db")
    
    snapshots = get_dev_snapshots(db)
    print(f"\nLoaded {len(snapshots)} dev-period snapshots (f2)")
    
    check_feature_contract(snapshots)
    print("✅ Feature contract passed")
    
    print("\nRunning EMA baseline...")
    t0 = time.time()
    stats = run_ema(db, journal, snapshots)
    t1 = time.time()
    
    print("\n" + "=" * 60)
    print("EMA BASELINE RESULTS")
    print("=" * 60)
    print(f"Total snapshots: {stats['total_snapshots']}")
    print(f"Decision breakdown:")
    for k, v in stats["decisions"].items():
        print(f"  {k}: {v}")
    print(f"  SUM: {stats['total_decisions']}")
    print(f"\nTrade count: {stats['trade_count']}")
    print(f"  Wins: {stats['wins']}")
    print(f"  Losses: {stats['losses']}")
    if stats['trade_count'] > 0:
        print(f"  Win rate: {stats['wins']/stats['trade_count']*100:.1f}%")
        print(f"  Avg gross R: {stats['avg_gross_r']:+.4f}")
        print(f"  Avg net R:   {stats['avg_net_r']:+.4f}")
        print(f"  Sum net R:   {stats['sum_net_r']:+.4f}")
        print(f"  Ambiguous exits: {stats['ambiguous_count']}")
        print(f"  Long/Short: {stats['long_count']}/{stats['short_count']}")
    print(f"\nRun time: {t1-t0:.1f}s")
    
    print("\n" + "=" * 60)
    print("FREEZING COIN-FLIP")
    print("=" * 60)
    freeze_coinflip(db, stats)
    
    with open("outputs/ema_trades_dev_v2.json", "w") as f:
        json.dump(stats["trades"], f, indent=2)
    
    journal.close()
    db.conn.close()
