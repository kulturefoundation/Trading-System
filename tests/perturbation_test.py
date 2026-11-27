import sqlite3
import os
import json
import hashlib
import random
from decimal import Decimal
from engine.journal import EventJournal
from engine.features import FeatureBuilder
from engine.database import TradingDatabase


NUMERIC_KEYS = ["open", "high", "low", "close", "volume", "funding_rate",
                "open_interest", "open_time_ms", "funding_time_ms"]


def make_perturbed_copy(src_path, dst_path, cutoff_seq, mode, rng):
    if os.path.exists(dst_path):
        os.remove(dst_path)
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(dst_path)
    src.backup(dst)
    src.close()
    
    triggers = dst.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
    for (t,) in triggers:
        dst.execute(f'DROP TRIGGER "{t}"')
    remaining = dst.execute("SELECT 1 FROM sqlite_master WHERE type='trigger'").fetchall()
    assert len(remaining) == 0, "Triggers still present after drop"
    
    if mode == "truncate":
        n = dst.execute("DELETE FROM event_journal WHERE seq > ?", (cutoff_seq,)).rowcount
    elif mode == "scramble":
        rows = dst.execute(
            "SELECT seq, payload_json FROM event_journal WHERE seq > ?",
            (cutoff_seq,)
        ).fetchall()
        n = 0
        for seq, payload_json in rows:
            try:
                payload = json.loads(payload_json)
            except json.JSONDecodeError:
                continue
            changed = False
            for k in NUMERIC_KEYS:
                if k in payload and payload[k] is not None:
                    try:
                        factor = Decimal(str(rng.uniform(0.1, 10.0)))
                        payload[k] = str(Decimal(str(payload[k])) * factor)
                        changed = True
                    except Exception:
                        pass
            if not changed:
                raise AssertionError(f"seq={seq}: no numeric field perturbed")
            new_json = json.dumps(payload, sort_keys=True, separators=(',', ':'))
            dst.execute("UPDATE event_journal SET payload_json = ? WHERE seq = ?",
                        (new_json, seq))
            n += 1
    else:
        raise ValueError(f"Unknown mode: {mode}")
    
    dst.commit()
    
    future_rows = dst.execute(
        "SELECT COUNT(*) FROM event_journal WHERE seq > ?", (cutoff_seq,)
    ).fetchone()[0]
    
    if mode == "truncate":
        assert dst.execute(
            "SELECT COUNT(*) FROM event_journal WHERE seq > ?", (cutoff_seq,)
        ).fetchone()[0] == 0, "Truncate didn't remove future rows"
    elif mode == "scramble":
        assert n == future_rows, f"Perturbed {n} rows but {future_rows} future rows exist"
    
    dst.close()
    return n


def compute_snapshot_hash(journal_path, symbol, seq_cutoff, bar_close_utc):
    journal = EventJournal(journal_path)
    fb = FeatureBuilder(journal)
    features = fb.build_snapshot(symbol, seq_cutoff=seq_cutoff, bar_close_utc=bar_close_utc)
    json_str = json.dumps(features, sort_keys=True, separators=(',', ':'), allow_nan=False)
    h = hashlib.sha256(json_str.encode()).hexdigest()
    journal.close()
    return h


def test_one_snapshot(snapshot_id, symbol, as_of, seq_cutoff, stored_hash):
    """Test one snapshot with both perturbation modes."""
    baseline_hash = compute_snapshot_hash("journal.db", symbol, seq_cutoff, as_of)
    
    results = {"snapshot_id": snapshot_id, "modes": {}}
    
    for mode in ["truncate", "scramble"]:
        try:
            rng = random.Random(hash((snapshot_id, mode)) & 0xFFFFFFFF)
            n = make_perturbed_copy("journal.db", "journal_perturb.db", seq_cutoff, mode, rng)
            perturbed_hash = compute_snapshot_hash(
                "journal_perturb.db", symbol, seq_cutoff, as_of
            )
            results["modes"][mode] = {
                "n_perturbed": n,
                "hash_match": perturbed_hash == baseline_hash,
            }
        except Exception as e:
            results["modes"][mode] = {"error": str(e)}
        finally:
            if os.path.exists("journal_perturb.db"):
                os.remove("journal_perturb.db")
    
    return results


def leaky_baseline_hash(snapshot_row):
    """Deliberately leak: use features from 100 seq events in the future."""
    snapshot_id, symbol, as_of, seq_cutoff = snapshot_row[:4]
    future_seq = seq_cutoff + 100
    journal = EventJournal("journal.db")
    fb = FeatureBuilder(journal)
    features = fb.build_snapshot(symbol, seq_cutoff=future_seq, bar_close_utc=as_of)
    json_str = json.dumps(features, sort_keys=True, separators=(',', ':'), allow_nan=False)
    h = hashlib.sha256(json_str.encode()).hexdigest()
    journal.close()
    return h


def run_negative_control(n_snapshots=20):
    print("\n=== NEGATIVE CONTROL ===")
    print("Testing deliberately leaky builder (must FAIL to prove test works)")
    
    db = TradingDatabase("test_desk.db")
    cursor = db.conn.cursor()
    cursor.execute("""
        SELECT snapshot_id, symbol, as_of_utc, journal_seq_cutoff
        FROM decision_snapshots
        WHERE journal_seq_cutoff > 1000 AND journal_seq_cutoff < 34000
        ORDER BY snapshot_id ASC
        LIMIT ?
    """, (n_snapshots,))
    rows = cursor.fetchall()
    db.conn.close()
    
    failed_count = 0
    passed_wrongly = 0
    
    for row in rows:
        snapshot_id, symbol, as_of, seq_cutoff = row
        leaky_hash = leaky_baseline_hash(row)
        
        try:
            rng = random.Random(hash((snapshot_id, "leaky")) & 0xFFFFFFFF)
            make_perturbed_copy("journal.db", "journal_perturb.db",
                                seq_cutoff, "truncate", rng)
            
            journal = EventJournal("journal_perturb.db")
            fb = FeatureBuilder(journal)
            future_seq = seq_cutoff + 100
            features = fb.build_snapshot(symbol, seq_cutoff=future_seq, bar_close_utc=as_of)
            json_str = json.dumps(features, sort_keys=True, separators=(',', ':'), allow_nan=False)
            truncated_leaky_hash = hashlib.sha256(json_str.encode()).hexdigest()
            journal.close()
        except Exception:
            truncated_leaky_hash = None
        finally:
            if os.path.exists("journal_perturb.db"):
                os.remove("journal_perturb.db")
        
        if truncated_leaky_hash != leaky_hash:
            failed_count += 1
        else:
            passed_wrongly += 1
    
    print(f"\n  Snapshots tested: {len(rows)}")
    print(f"  Leak DETECTED (correct): {failed_count}")
    print(f"  Leak MISSED (test is broken): {passed_wrongly}")
    
    if passed_wrongly > 0:
        print(f"\n  ❌ NEGATIVE CONTROL FAILED")
        return False
    else:
        print(f"\n  ✅ NEGATIVE CONTROL PASSED")
        return True


def run_real_test(n_samples=200):
    print(f"\n=== REAL PERTURBATION TEST ({n_samples} snapshots) ===")
    
    db = TradingDatabase("test_desk.db")
    cursor = db.conn.cursor()
    
    cursor.execute("SELECT snapshot_id FROM decision_snapshots ORDER BY snapshot_id ASC LIMIT 30")
    early = [r[0] for r in cursor.fetchall()]
    
    cursor.execute("SELECT snapshot_id FROM decision_snapshots ORDER BY snapshot_id DESC LIMIT 30")
    late = [r[0] for r in cursor.fetchall()]
    
    rng = random.Random(42)
    all_ids = [r[0] for r in cursor.execute("SELECT snapshot_id FROM decision_snapshots").fetchall()]
    random_ids = rng.sample(all_ids, min(n_samples - 60, len(all_ids)))
    
    sample_ids = list(set(early + late + random_ids))
    
    placeholders = ','.join(['?'] * len(sample_ids))
    cursor.execute(f"""
        SELECT snapshot_id, symbol, as_of_utc, journal_seq_cutoff, features_hash
        FROM decision_snapshots
        WHERE snapshot_id IN ({placeholders})
    """, sample_ids)
    rows = cursor.fetchall()
    db.conn.close()
    
    print(f"Sampled {len(rows)} snapshots")
    
    passed = 0
    failed = 0
    no_ops = 0
    
    for i, row in enumerate(rows):
        snapshot_id, symbol, as_of, seq_cutoff, stored_hash = row
        
        try:
            result = test_one_snapshot(snapshot_id, symbol, as_of, seq_cutoff, stored_hash)
        except Exception as e:
            failed += 1
            print(f"  FAIL (exception) snapshot={snapshot_id}: {e}")
            continue
        
        if "error" in result["modes"]["truncate"] or "error" in result["modes"]["scramble"]:
            failed += 1
            print(f"  FAIL (error) snapshot={snapshot_id}")
            continue
        
        truncate_ok = result["modes"]["truncate"]["hash_match"]
        scramble_ok = result["modes"]["scramble"]["hash_match"]
        truncate_noop = result["modes"]["truncate"]["n_perturbed"] == 0 and seq_cutoff < 39000
        scramble_noop = result["modes"]["scramble"]["n_perturbed"] == 0 and seq_cutoff < 39000
        
        if truncate_noop or scramble_noop:
            no_ops += 1
        
        if truncate_ok and scramble_ok:
            passed += 1
        else:
            failed += 1
            print(f"  FAIL snapshot={snapshot_id} seq={seq_cutoff} "
                  f"trunc={truncate_ok} scr={scramble_ok}")
        
        if (i + 1) % 20 == 0:
            print(f"  Progress: {i+1}/{len(rows)} | passed={passed}, failed={failed}")
    
    print(f"\n  Tested: {passed + failed}")
    print(f"  Passed: {passed}")
    print(f"  Failed: {failed}")
    print(f"  No-ops: {no_ops}")
    
    assert passed + failed == len(rows), \
        f"Accounting error: {passed}+{failed} != {len(rows)}"
    
    return failed == 0 and no_ops == 0


if __name__ == "__main__":
    print("=" * 60)
    print("PERTURBATION LOOKAHEAD TEST - HARDENED")
    print("=" * 60)
    
    nc_ok = run_negative_control(n_snapshots=20)
    if not nc_ok:
        print("\n❌ ABORT: Negative control failed.")
        exit(1)
    
    real_ok = run_real_test(n_samples=200)
    
    print("\n" + "=" * 60)
    if nc_ok and real_ok:
        print("✅ OVERALL: PASS - Lookahead-free verified")
    else:
        print("❌ OVERALL: FAIL")
    print("=" * 60)
