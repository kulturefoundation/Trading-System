"""
Backfill historical funding events into journal.db.
Fetches from Binance funding rate endpoint.
Writes with event_time = funding settlement time.
"""
import requests
import time
import json
from datetime import datetime, timezone
from engine.journal import EventJournal


def fetch_funding_page(symbol, start_ms, end_ms, limit=1000):
    url = "https://fapi.binance.com/fapi/v1/fundingRate"
    params = {"symbol": symbol, "startTime": start_ms, "endTime": end_ms, "limit": limit}
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, timeout=10)
            if r.status_code == 200:
                return r.json()
            time.sleep(2)
        except requests.exceptions.RequestException:
            time.sleep(2)
    return None


def backfill_funding_journal(symbol="BTCUSDT", days=1460, batch_size=500, journal=None):
    if journal is None:
        journal = EventJournal()
    
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - (days * 24 * 60 * 60 * 1000)
    
    print(f"Backfilling {days} days of {symbol} FUNDING events to journal...")
    
    all_funding = []
    cursor = start_ms
    
    while cursor < end_ms:
        page = fetch_funding_page(symbol, cursor, end_ms)
        if not page:
            print(f"Fetch failed at {cursor}. Stopping.")
            break
        if len(page) == 0:
            break
        all_funding.extend(page)
        last_ts = page[-1]["fundingTime"]
        if last_ts <= cursor:
            break
        cursor = last_ts + 1
        time.sleep(0.1)
    
    print(f"Fetched {len(all_funding)} funding records.")
    
    if len(all_funding) == 0:
        return 0
    
    # Sort by fundingTime ascending
    all_funding.sort(key=lambda x: x["fundingTime"])
    
    # Batch write
    events = []
    for f in all_funding:
        events.append({
            "event_type": "FUNDING",
            "priority": "MEDIUM",
            "symbol": symbol,
            "source": "binance_backfill_funding",
            "event_time_utc": datetime.fromtimestamp(f["fundingTime"] / 1000, tz=timezone.utc).isoformat(),
            "payload": {
                "funding_rate": float(f["fundingRate"]),
                "funding_time_ms": f["fundingTime"],
                "provenance": "backfill",
            }
        })
    
    total_written = 0
    for i in range(0, len(events), batch_size):
        batch = events[i:i+batch_size]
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
    n = backfill_funding_journal("BTCUSDT", days=1460, batch_size=500)
    print(f"Funding backfill complete. {n} new events written to journal.")
