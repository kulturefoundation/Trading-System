import sqlite3
import json

conn = sqlite3.connect("test_desk.db")
cursor = conn.cursor()

# Sample 100 random matching (symbol, as_of) pairs
cursor.execute("""
    SELECT f1.snapshot_id, f1.features_json, f2.features_json
    FROM decision_snapshots f1
    JOIN decision_snapshots f2
      ON f1.symbol = f2.symbol 
     AND f1.as_of_utc = f2.as_of_utc
     AND f1.journal_seq_cutoff = f2.journal_seq_cutoff
    WHERE f1.feature_set_ver = 'f1' AND f2.feature_set_ver = 'f2'
    ORDER BY RANDOM()
    LIMIT 100
""")

mismatches = 0
checked = 0
only_ema9_new = 0

for sid1, json1, json2 in cursor.fetchall():
    f1 = json.loads(json1)
    f2 = json.loads(json2)
    checked += 1
    
    # All f1 keys must exist in f2 with same values
    diffs = []
    for k in f1:
        if k not in f2:
            diffs.append(f"MISSING_IN_F2: {k}")
        elif f1[k] != f2[k]:
            diffs.append(f"CHANGED: {k}")
    
    # Only ema_9 should be new
    new_keys = set(f2) - set(f1)
    if new_keys == {"ema_9"}:
        only_ema9_new += 1
    elif new_keys:
        diffs.append(f"UNEXPECTED_NEW_KEYS: {new_keys}")
    
    if diffs:
        mismatches += 1
        if mismatches <= 3:
            print(f"  Snapshot {sid1}: {diffs}")

print(f"\nRegression check (f1 vs f2):")
print(f"  Checked: {checked}")
print(f"  Mismatches: {mismatches}")
print(f"  Only ema_9 new: {only_ema9_new}/{checked}")
conn.close()

if mismatches == 0 and only_ema9_new == checked:
    print("  ✅ PASS: Only ema_9 added, nothing else changed")
else:
    print("  ❌ FAIL: Unexpected changes between f1 and f2")
