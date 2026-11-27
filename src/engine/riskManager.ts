import type { PriceActionSignal } from './priceAction.js';
import type { SentimentSignal } from './sentiment.js';

export interface RiskEvaluation {
  veto: boolean;
  reason: string;
}

export class RiskManager {
  vetoTrade(paSignal: PriceActionSignal, sentimentSignal: SentimentSignal): RiskEvaluation {
    if (paSignal === 'BUY' && sentimentSignal === 'EXTREME_GREED') {
      return {
        veto: true,
        reason: 'VETO: Trying to buy while retail is extremely greedy. Trap incoming.',
      };
    }
    if (paSignal === 'SELL' && sentimentSignal === 'EXTREME_FEAR') {
      return {
        veto: true,
        reason: 'VETO: Trying to short while retail is panicking. Short squeeze incoming.',
      };
    }
    return {
      veto: false,
      reason: 'APPROVED',
    };
  }
}
