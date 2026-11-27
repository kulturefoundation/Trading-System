"""
Runs a baseline over all snapshots. Reads features only. Writes simulated_trades.
"""
from engine.baselines import EMABaseline
from engine.configs import ConfigRegistry
from engine.simulator import Simulator, CostModel


def run_ema_baseline(db, journal, snapshot_rows, cost_model, sim_ver="ema_1.0"):
    """
    snapshot_rows: list of dicts with keys
        snapshot_id, as_of_utc, feature_json, symbol
    Returns: list of trade results.
    """
    baseline = EMABaseline()
    baseline.reset()
    
    # Freeze config
    registry = ConfigRegistry(db)
    config_dict = baseline.config_hash_inputs()
    registry.freeze(baseline.CONFIG_ID, baseline.CONFIG_VER, config_dict)
    registry.verify(baseline.CONFIG_ID, config_dict)
    
    sim = Simulator(db, journal, cost_model)
    sim.SIM_VER = sim_ver
    
    results = []
    open_position = None  # dict with direction, entry_time, stop_mult
    
    for row in snapshot_rows:
        features = row["feature_json"]
        if isinstance(features, str):
            import json
            features = json.loads(features)
        
        decision = baseline.evaluate(features)
        
        if decision["action"] == "WAIT":
            continue
        
        if open_position is not None:
            # Check exit: opposite cross or stop (stop handled by simulator's max_bars)
            if decision["action"] == "ENTER" and decision["direction"] != open_position["direction"]:
                # Exit and reverse
                sim.simulate(
                    snapshot_id=row["snapshot_id"],
                    strategy_id=baseline.CONFIG_ID,
                    direction=open_position["direction"],
                    entry_bar_time=open_position["entry_time"],
                    stop_distance_atr=open_position["stop_mult"],
                    target_distance_atr=999.0,  # No target, exit only on reverse/stop
                    atr_value=features["atr_14"]["value"],
                    max_bars=24
                )
                results.append({"exit_at": row["snapshot_id"]})
                open_position = {"direction": decision["direction"],
                                 "entry_time": row["as_of_utc"],
                                 "stop_mult": decision["stop_atr_mult"]}
            continue
        
        if decision["action"] == "ENTER":
            open_position = {"direction": decision["direction"],
                             "entry_time": row["as_of_utc"],
                             "stop_mult": decision["stop_atr_mult"]}
    
    # Close any final position at end of data
    if open_position is not None:
        last = snapshot_rows[-1]
        last_features = last["feature_json"]
        if isinstance(last_features, str):
            import json
            last_features = json.loads(last_features)
        if last_features.get("atr_14", {}).get("value"):
            sim.simulate(
                snapshot_id=last["snapshot_id"],
                strategy_id=baseline.CONFIG_ID,
                direction=open_position["direction"],
                entry_bar_time=open_position["entry_time"],
                stop_distance_atr=open_position["stop_mult"],
                target_distance_atr=999.0,
                atr_value=last_features["atr_14"]["value"],
                max_bars=24
            )
    
    return results
