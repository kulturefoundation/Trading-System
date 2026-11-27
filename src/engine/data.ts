export interface Candle {
  timestamp: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface MarketDataResult {
  candles: Candle[];
  fundingRate: number;
  fundingSource: string;
}

export async function fetchBinanceKlines(
  symbol = 'BTCUSDT',
  interval = '1m',
  limit = 100
): Promise<Candle[]> {
  const endpoints = [
    `https://api.binance.com/api/v3/klines?symbol=${symbol}&interval=${interval}&limit=${limit}`,
    `https://data-api.binance.vision/api/v3/klines?symbol=${symbol}&interval=${interval}&limit=${limit}`,
  ];

  let lastError = 'Unknown error fetching klines';

  for (const url of endpoints) {
    try {
      const response = await fetch(url);
      if (!response.ok) {
        lastError = `HTTP ${response.status} from ${url}`;
        continue;
      }
      const data = (await response.json()) as unknown[][];
      if (!Array.isArray(data) || data.length === 0) {
        lastError = `Invalid klines payload from ${url}`;
        continue;
      }

      return data.map((row) => ({
        timestamp: Number(row[0]),
        open: Number(row[1]),
        high: Number(row[2]),
        low: Number(row[3]),
        close: Number(row[4]),
        volume: Number(row[5]),
      }));
    } catch (err) {
      lastError = err instanceof Error ? err.message : String(err);
    }
  }

  throw new Error(`Failed to fetch Binance klines: ${lastError}`);
}

export class DataAgent {
  public readonly symbol: string;

  constructor(symbol = 'BTCUSDT') {
    this.symbol = symbol;
  }

  async getMarketData(interval = '1m', limit = 100): Promise<MarketDataResult> {
    const candles = await fetchBinanceKlines(this.symbol, interval, limit);

    let fundingRate = 0;
    let fundingSource = 'binance-futures';

    try {
      const fundingUrl = `https://fapi.binance.com/fapi/v1/premiumIndex?symbol=${this.symbol}`;
      const fundingRes = await fetch(fundingUrl);
      if (!fundingRes.ok) {
        fundingSource = `unavailable (HTTP ${fundingRes.status})`;
      } else {
        const fundingData = (await fundingRes.json()) as { lastFundingRate?: string };
        if (fundingData && fundingData.lastFundingRate !== undefined) {
          fundingRate = Number(fundingData.lastFundingRate);
        } else {
          fundingSource = 'unavailable (missing lastFundingRate)';
        }
      }
    } catch (err) {
      fundingSource = `unavailable (${err instanceof Error ? err.message : String(err)})`;
    }

    return { candles, fundingRate, fundingSource };
  }
}
