import ccxt.async_support as ccxt_async
import os
import asyncio
from dotenv import load_dotenv

load_dotenv()

def get_decimals(step_size):
    s = format(step_size, 'f').rstrip('0')
    if '.' in s:
        return len(s.split('.')[1])
    return 0

async def retry_call(coro_func, max_retries=3, delay=2):
    for attempt in range(max_retries):
        try:
            return await coro_func()
        except Exception as e:
            if attempt == max_retries - 1:
                raise
            print(f"  [RETRY {attempt+1}/{max_retries}] Network error: {e}. Sleeping {delay}s...")
            await asyncio.sleep(delay)
            delay *= 2

async def run_gateway_test():
    print("=== RISK GATEWAY: RETRY-NETWORK TEST ===")
    
    api_key = os.getenv("BINANCE_DEMO_API_KEY")
    secret = os.getenv("BINANCE_DEMO_SECRET")

    exchange = ccxt_async.binanceusdm({
        'apiKey': api_key,
        'secret': secret,
        'enableRateLimit': True,
        'options': {'adjustForTimeDifference': True},
        'timeout': 30000,
    })
    exchange.enableDemoTrading(True)
    symbol = 'BTC/USDT'

    try:
        # Retry loading markets
        await retry_call(lambda: exchange.load_markets())
        market = exchange.market(symbol)
        
        ticker = await retry_call(lambda: exchange.fetch_ticker(symbol))
        price = ticker['last']
        print(f"Current BTC Price: ${price:.2f}")

        price_decimals = get_decimals(market['precision']['price'])
        amount_decimals = get_decimals(market['precision']['amount'])
        print(f"Price Decimals: {price_decimals}, Amount Decimals: {amount_decimals}")

        amount = round(55 / price, amount_decimals)
        
        # 1. BUY
        print("\n[ACTION] Market BUY...")
        order = await retry_call(lambda: exchange.create_market_buy_order(symbol, amount))
        print(f"Filled! ID: {order['id']}")
        
        sl_price = round(price * 0.985, price_decimals)
        tp_price = round(price * 1.015, price_decimals)
        
        sl_str = f"{sl_price:.{price_decimals}f}"
        tp_str = f"{tp_price:.{price_decimals}f}"
        amount_str = f"{amount:.{amount_decimals}f}"
        
        print(f"\n[ACTION] Stop Loss at ${sl_str}...")
        sl_params = {
            'algoType': 'CONDITIONAL',
            'symbol': 'BTCUSDT',
            'side': 'SELL',
            'type': 'STOP_MARKET',
            'triggerPrice': sl_str,
            'quantity': amount_str,
            'reduceOnly': 'true',
            'positionSide': 'BOTH',
            'workingType': 'MARK_PRICE'
        }
        sl_order = await retry_call(lambda: exchange.fapiPrivatePostAlgoOrder(sl_params))
        print(f"Stop Loss placed! Algo ID: {sl_order.get('algoId')}")
        
        print(f"\n[ACTION] Take Profit at ${tp_str}...")
        tp_params = {
            'algoType': 'CONDITIONAL',
            'symbol': 'BTCUSDT',
            'side': 'SELL',
            'type': 'TAKE_PROFIT_MARKET',
            'triggerPrice': tp_str,
            'quantity': amount_str,
            'reduceOnly': 'true',
            'positionSide': 'BOTH',
            'workingType': 'MARK_PRICE'
        }
        tp_order = await retry_call(lambda: exchange.fapiPrivatePostAlgoOrder(tp_params))
        print(f"Take Profit placed! Algo ID: {tp_order.get('algoId')}")

        print("\n[CLEANUP] Sleeping 2s...")
        await asyncio.sleep(2)
        print("[CLEANUP] Closing position...")
        close_order = await retry_call(lambda: exchange.create_market_sell_order(symbol, amount, {'reduceOnly': True}))
        print(f"Closed! ID: {close_order['id']}")

        print("\n=== TEST COMPLETE: GATEWAY IS FUNCTIONAL ===")

    except Exception as e:
        print(f"\n[ERROR] {e}")
        print("[EMERGENCY] Fetching position and closing...")
        try:
            positions = await retry_call(lambda: exchange.fetch_positions([symbol]))
            for pos in positions:
                if float(pos.get('contracts', 0)) > 0:
                    print(f"Found position: {pos['contracts']} contracts")
                    await retry_call(lambda: exchange.create_market_sell_order(symbol, float(pos['contracts']), {'reduceOnly': True}))
                    print("Emergency close successful.")
                    break
            else:
                print("No position found - already flat.")
        except Exception as e2:
            print(f"Emergency close failed: {e2}")
    finally:
        await exchange.close()

if __name__ == "__main__":
    asyncio.run(run_gateway_test())
