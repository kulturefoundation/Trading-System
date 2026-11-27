export type SentimentSignal = 'EXTREME_GREED' | 'EXTREME_FEAR' | 'NEUTRAL';

export interface SentimentEvaluation {
  signal: SentimentSignal;
  reason: string;
}

export class SentimentAgent {
  evaluate(fundingRate: number): SentimentEvaluation {
    if (fundingRate > 0.0005) {
      return {
        signal: 'EXTREME_GREED',
        reason: 'Funding rate too high. Retail is over-leveraged long.',
      };
    }
    if (fundingRate < -0.0005) {
      return {
        signal: 'EXTREME_FEAR',
        reason: 'Funding rate too low. Retail is over-leveraged short.',
      };
    }
    return {
      signal: 'NEUTRAL',
      reason: 'Sentiment is balanced.',
    };
  }
}
