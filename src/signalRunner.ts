import fs from 'node:fs';
import path from 'node:path';
import { fetchBinanceKlines, type Candle } from './engine/data.js';
import { calculateEma } from './engine/priceAction.js';
import { sendTelegram } from './telegram.js';

export interface SignalLogEntry {
  timestamp: string;
  pair: string;
  action: 'LONG' | 'SHORT';
  entry_price: number;
  stop_loss: number;
  take_profit: number;
}

export interface ScalperSnapshot {
  checkedAt: string;
  candleTimeUtc: string;
  candleTimestampMs: number;
  pair: string;
  price: number;
  ema9: number;
  ema21: number;
  atr: number;
  trend: 'UP' | 'DOWN';
  crossover: 'LONG' | 'SHORT' | 'NONE';
  statusText: string;
  signalLogged: SignalLogEntry | null;
}

const SIGNALS_FILE = path.resolve(process.cwd(), 'outputs', 'signals.jsonl');
const signalMemory: SignalLogEntry[] = [];
let initializedSignals = false;
let lastCandleTime: number | null = null;

function ensureSignalsLoaded(): void {
  if (initializedSignals) return;
  initializedSignals = true;
  try {
    if (fs.existsSync(SIGNALS_FILE)) {
      const content = fs.readFileSync(SIGNALS_FILE, 'utf-8');
      for (const line of content.split('\n')) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        try {
          signalMemory.push(JSON.parse(trimmed) as SignalLogEntry);
        } catch {
          // Ignore malformed JSONL line
        }
      }
    }
  } catch (err) {
    console.warn('Could not read outputs/signals.jsonl:', err);
  }
}

export function getSignals(): SignalLogEntry[] {
  ensureSignalsLoaded();
  return [...signalMemory].reverse();
}

function calculateAtr(candles: Candle[], period = 14): number[] {
  const tr: number[] = [];
  for (let i = 0; i < candles.length; i++) {
    const highLow = Math.abs(candles[i].high - candles[i].low);
    if (i === 0) {
      tr.push(highLow);
    } else {
      const prevClose = candles[i - 1].close;
      const highPrevClose = Math.abs(candles[i].high - prevClose);
      const lowPrevClose = Math.abs(candles[i].low - prevClose);
      tr.push(Math.max(highLow, highPrevClose, lowPrevClose));
    }
  }

  return tr.map((_, idx) => {
    if (idx + 1 < period) return NaN;
    const slice = tr.slice(idx + 1 - period, idx + 1);
    return slice.reduce((acc, v) => acc + v, 0) / period;
  });
}

function formatUtcHms(date: Date): string {
  const hh = String(date.getUTCHours()).padStart(2, '0');
  const mm = String(date.getUTCMinutes()).padStart(2, '0');
  const ss = String(date.getUTCSeconds()).padStart(2, '0');
  return `${hh}:${mm}:${ss} UTC`;
}

function formatUtcHm(ms: number): string {
  const d = new Date(ms);
  const hh = String(d.getUTCHours()).padStart(2, '0');
  const mm = String(d.getUTCMinutes()).padStart(2, '0');
  return `${hh}:${mm} UTC`;
}

async function logSignal(
  timestamp: string,
  action: 'LONG' | 'SHORT',
  price: number,
  atr: number,
  notifyTelegram: boolean
): Promise<SignalLogEntry> {
  ensureSignalsLoaded();
  const safeAtr = Number.isFinite(atr) ? atr : 0;
  const sl = action === 'LONG' ? price - safeAtr * 2.0 : price + safeAtr * 2.0;
  const tp = action === 'LONG' ? price + safeAtr * 3.0 : price - safeAtr * 3.0;

  const entry: SignalLogEntry = {
    timestamp,
    pair: 'BTCUSDT',
    action,
    entry_price: price,
    stop_loss: sl,
    take_profit: tp,
  };

  signalMemory.push(entry);

  try {
    fs.mkdirSync(path.dirname(SIGNALS_FILE), { recursive: true });
    fs.appendFileSync(SIGNALS_FILE, JSON.stringify(entry) + '\n', 'utf-8');
  } catch (err) {
    console.warn('Could not persist signal to outputs/signals.jsonl:', err);
  }

  if (notifyTelegram) {
    const msg = `🚨 *${action} SIGNAL* 🚨\n\n*Pair:* BTCUSDT\n*Entry:* $${price.toFixed(2)}\n*SL:* $${sl.toFixed(2)}\n*TP:* $${tp.toFixed(2)}`;
    await sendTelegram(msg);
  }

  return entry;
}

export async function checkScalperOnce(
  notifyTelegram = true,
  forceCheck = false
): Promise<ScalperSnapshot> {
  const candles = await fetchBinanceKlines('BTCUSDT', '1m', 100);
  if (candles.length < 25) {
    throw new Error('Insufficient candle history from Binance');
  }

  const closes = candles.map((c) => c.close);
  const ema9Series = calculateEma(closes, 9);
  const ema21Series = calculateEma(closes, 21);
  const atrSeries = calculateAtr(candles, 14);

  const lastIdx = candles.length - 2;
  const prevIdx = candles.length - 3;

  const lastCandle = candles[lastIdx];
  const lastEma9 = ema9Series[lastIdx];
  const lastEma21 = ema21Series[lastIdx];
  const lastAtr = atrSeries[lastIdx];
  const prevEma9 = ema9Series[prevIdx];
  const prevEma21 = ema21Series[prevIdx];

  const longSignal = lastEma9 > lastEma21 && prevEma9 <= prevEma21;
  const shortSignal = lastEma9 < lastEma21 && prevEma9 >= prevEma21;

  const now = new Date();
  const timestampUtc = formatUtcHms(now);
  const trend: 'UP' | 'DOWN' = lastEma9 > lastEma21 ? 'UP' : 'DOWN';

  let crossover: 'LONG' | 'SHORT' | 'NONE' = 'NONE';
  let statusText = 'Waiting for next candle to close...';
  let signalLogged: SignalLogEntry | null = null;

  const isNewCandle = forceCheck || lastCandle.timestamp !== lastCandleTime;

  if (isNewCandle) {
    if (longSignal) {
      crossover = 'LONG';
      statusText = 'LONG SIGNAL! Price crossed UP.';
      signalLogged = await logSignal(timestampUtc, 'LONG', lastCandle.close, lastAtr, notifyTelegram);
    } else if (shortSignal) {
      crossover = 'SHORT';
      statusText = 'SHORT SIGNAL! Price crossed DOWN.';
      signalLogged = await logSignal(timestampUtc, 'SHORT', lastCandle.close, lastAtr, notifyTelegram);
    } else {
      statusText =
        trend === 'UP' ? 'Waiting... (Trend is UP)' : 'Waiting... (Trend is DOWN)';
    }
    lastCandleTime = lastCandle.timestamp;
  }

  return {
    checkedAt: now.toISOString(),
    candleTimeUtc: formatUtcHm(lastCandle.timestamp),
    candleTimestampMs: lastCandle.timestamp,
    pair: 'BTCUSDT',
    price: lastCandle.close,
    ema9: lastEma9,
    ema21: lastEma21,
    atr: Number.isFinite(lastAtr) ? lastAtr : 0,
    trend,
    crossover,
    statusText,
    signalLogged,
  };
}
