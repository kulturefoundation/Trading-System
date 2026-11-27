"""
Batched candle backfill. 4 years. Drops forming bar. Uses close-time as event_time.
"""
import requests
import time
import json
from datetime import datetime, timezone
from engine.journal import EventJournal


def fetch_klines(symbol="BTCUSDT", interval="1h", start_ms=0, end_ms=None, limit=1000):
    url = "https://fapi.binance.com/fapi/v1/klines"
    params = {"symbol": symbol, "interval": interval, "limit": limit}
    if end_ms:
        params["endTime"] = end_ms
    if start_ms:
        params["startTime"] = start_ms
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, timeout=10)
            if r.status_code == 200:
                return r.json()
            elif r.status_code == 429:
                time.sleep(2)
        except requests.exceptions.RequestException:
            time.sleep(2)
    return None


def backfill_candles_batched(symbol="BTCUSDT", interval="1h", days=1460, batch_size=500, journal=None):
    if journal is None:
        journal = EventJournal()
    
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - (days * 24 * 60 * 60 * 1000)
    
    print(f"Backfilling {days} days of {interval} {symbol} candles...")
    
    all_bars = []
    cursor = start_ms
    
    while cursor < end_ms:
        page = fetch_klines(symbol, interval, start_ms=cursor, end_ms=end_ms, limit=1000)
        if not page:
            print(f"Fetch failed at {cursor}. Stopping.")
            break
        if len(page) == 0:
            break
        all_bars.extend(page)
        last_open_time = page[-1][0]
        if last_open_time <= cursor:
            break
        cursor = last_open_time + 1
        time.sleep(0.1)
    
    print(f"Fetched {len(all_bars)} raw bars.")
    
    if len(all_bars) > 0:
        all_bars = all_bars[:-1]
        print(f"Dropped forming bar. {len(all_bars)} bars remain.")
    
    all_bars.sort(key=lambda x: x[0])
    
    events_to_write = []
    for bar in all_bars:
        open_time_ms = bar[0]
        close_time_ms = bar[6]
        events_to_write.append({
            "event_type": "BAR_CLOSE", "priority": "MEDIUM",
            "symbol": symbol, "source": "binance_backfill",
            "event_time_utc": datetime.fromtimestamp(close_time_ms / 1000, tz=timezone.utc).isoformat(),
            "payload": {
                "open_time_ms": open_time_ms,
                "open": float(bar[1]), "high": float(bar[2]),
                "low": float(bar[3]), "close": float(bar[4]),
                "volume": float(bar[5]), "provenance": "backfill",
            }
        })
    
    total_written = 0
    for i in range(0, len(events_to_write), batch_size):
        batch = events_to_write[i:i+batch_size]
        written = 0
        for ev in batch:
            _, status = journal.write_event(
                ev["event_type"], ev["priority"], ev["symbol"],
                ev["source"], ev["event_time_utc"], ev["payload"]
            )
            if status == "WRITTEN":
                written += 1
        total_written += written
        print(f"Batch {i//batch_size + 1}: wrote {written}/{len(batch)} (total {total_written})")
    
    ok, msg = journal.verify_chain()
    print(f"Chain verification: {msg}")
    return total_written


if __name__ == "__main__":
    n = backfill_candles_batched("BTCUSDT", "1h", days=1460, batch_size=500)
    print(f"Backfill complete. {n} new events written.")
