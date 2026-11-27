import type { Candle } from './data.js';

export type PriceActionSignal = 'BUY' | 'SELL' | 'WAIT';

export interface PriceActionEvaluation {
  signal: PriceActionSignal;
  reason: string;
  ema21: number;
  currentClose: number;
  closePosition: number;
}

export function calculateEma(values: number[], span: number): number[] {
  if (values.length === 0) return [];
  const alpha = 2 / (span + 1);
  const ema: number[] = [values[0]];
  for (let i = 1; i < values.length; i++) {
    ema.push(alpha * values[i] + (1 - alpha) * ema[i - 1]);
  }
  return ema;
}

export class PriceActionAgent {
  evaluate(candles: Candle[]): PriceActionEvaluation {
    if (candles.length < 2) {
      throw new Error('At least 2 candles are required to evaluate price action');
    }

    const closes = candles.map((c) => c.close);
    const ema21Series = calculateEma(closes, 21);
    const ema21 = ema21Series[ema21Series.length - 2];
    const lastCandle = candles[candles.length - 1];
    const currentClose = lastCandle.close;

    const candleRange = lastCandle.high - lastCandle.low;
    const closePosition =
      candleRange > 0 ? (currentClose - lastCandle.low) / candleRange : 0;

    const isStrongBull = closePosition > 0.75;

    if (currentClose > ema21 && isStrongBull) {
      return {
        signal: 'BUY',
        reason: 'Price above 21 EMA + Strong Bull Bar',
        ema21,
        currentClose,
        closePosition,
      };
    }

    if (currentClose < ema21 && closePosition < 0.25) {
      return {
        signal: 'SELL',
        reason: 'Price below 21 EMA + Strong Bear Bar',
        ema21,
        currentClose,
        closePosition,
      };
    }

    return {
      signal: 'WAIT',
      reason: 'No clear price action setup',
      ema21,
      currentClose,
      closePosition,
    };
  }
}
