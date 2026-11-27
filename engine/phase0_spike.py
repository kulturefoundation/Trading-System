import ccxt
import os
import json
from dotenv import load_dotenv

load_dotenv()

def run_spike():
    print("=== PHASE 0: EXCHANGE BEHAVIOUR SPIKE ===")
    
    api_key = os.getenv("BINANCE_DEMO_API_KEY")
    secret = os.getenv("BINANCE_DEMO_SECRET")
    
    if not api_key or not secret:
        print("ERROR: Missing keys.")
        return

    exchange = ccxt.binance({
        'apiKey': api_key,
        'secret': secret,
        'enableRateLimit': True,
        'options': {
            'defaultType': 'future',
            'adjustForTimeDifference': True,
        }
    })
    exchange.enableDemoTrading(True)

    try:
        print("\n[1] Checking Position Mode...")
        position_mode = exchange.fapiPrivateGetPositionSideDual()
        print(f"Response: {json.dumps(position_mode, indent=2)}")
        
        print("\n[2] Checking Exchange Rules (Filters)...")
        markets = exchange.load_markets()
        btc_market = markets['BTC/USDT']
        print(f"Min Amount: {btc_market['limits']['amount']['min']}")
        print(f"Min Cost: {btc_market['limits']['cost']['min']}")
        print(f"Price Precision: {btc_market['precision']['price']}")
        
        print("\n[3] Checking Demo Balance...")
        balance = exchange.fetch_balance()
        usdt_balance = balance['USDT']['free']
        print(f"Free USDT: {usdt_balance}")

        print("\n=== SPIKE COMPLETE ===")
        
    except Exception as e:
        print(f"API Error: {e}")

if __name__ == "__main__":
    run_spike()
