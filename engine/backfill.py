import requests
import time
from .database import TradingDatabase

def fetch_with_retry(url, max_retries=3):
    for attempt in range(max_retries):
        try:
            response = requests.get(url, timeout=10)
            if response.status_code == 200:
                return response.json()
            elif response.status_code == 429:
                time.sleep(2)
            else:
                time.sleep(1)
        except requests.exceptions.RequestException:
            time.sleep(2)
    return None

def backfill_funding(symbol="BTCUSDT", days=90, max_iterations=10, db=None):
    if db is None:
        db = TradingDatabase()
        own_db = True
    else:
        own_db = False
        
    print(f"Starting Backfill for {symbol}...")
    
    end_time = int(time.time() * 1000)
    current_start = end_time - (days * 24 * 60 * 60 * 1000)
    total_saved = 0
    iterations = 0
    
    while current_start < end_time and iterations < max_iterations:
        url = f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={symbol}&startTime={current_start}&endTime={end_time}&limit=1000"
        data = fetch_with_retry(url)
        
        if not data or len(data) == 0:
            break
            
        cursor = db.conn.cursor()
        collected_at = int(time.time() * 1000)
        
        for item in data:
            timestamp = int(item['fundingTime'])
            rate = float(item['fundingRate'])
            
            cursor.execute("""
            INSERT OR IGNORE INTO market_data 
            (symbol, data_type, interval, timestamp_utc, collected_at_utc, funding_rate, source_endpoint) 
            VALUES (?, 'FUNDING', '8h', ?, ?, ?, 'fapi/v1/fundingRate')
            """, (symbol, timestamp, collected_at, rate))
            
            if cursor.rowcount > 0:
                total_saved += 1
                
        db.conn.commit()
        
        last_timestamp = int(data[-1]['fundingTime'])
        next_start = last_timestamp + 1
        
        if next_start <= current_start:
            break
            
        current_start = next_start
        iterations += 1
        time.sleep(0.01)
    
    print(f"Backfill complete for {symbol}. Saved {total_saved} new records.")
    
    if own_db:
        db.conn.close()

if __name__ == "__main__":
    backfill_funding("BTCUSDT", 90)
