import { DataAgent } from './engine/data.js';
import { PriceActionAgent } from './engine/priceAction.js';
import { SentimentAgent } from './engine/sentiment.js';
import { RiskManager } from './engine/riskManager.js';
import { sendTelegram } from './telegram.js';

export interface WarRoomRunResult {
  checkedAt: string;
  symbol: string;
  price: number;
  fundingRate: number;
  fundingSource: string;
  priceAction: {
    signal: string;
    reason: string;
    ema21: number;
    closePosition: number;
  };
  sentiment: {
    signal: string;
    reason: string;
  };
  riskManager: {
    veto: boolean;
    reason: string;
  };
  tradeApproved: boolean;
  stopLoss: number | null;
  takeProfit: number | null;
  telegramSent: boolean;
  telegramStatus: string;
}

export async function runWarRoom(notifyTelegram = true): Promise<WarRoomRunResult> {
  const dataAgent = new DataAgent('BTCUSDT');
  const paAgent = new PriceActionAgent();
  const sentAgent = new SentimentAgent();
  const riskAgent = new RiskManager();

  const { candles, fundingRate, fundingSource } = await dataAgent.getMarketData();
  const paEval = paAgent.evaluate(candles);
  const sentEval = sentAgent.evaluate(fundingRate);
  const riskEval = riskAgent.vetoTrade(paEval.signal, sentEval.signal);

  const lastPrice = candles[candles.length - 1].close;
  const tradeApproved = (paEval.signal === 'BUY' || paEval.signal === 'SELL') && !riskEval.veto;

  let stopLoss: number | null = null;
  let takeProfit: number | null = null;
  let telegramSent = false;
  let telegramStatus = 'Not triggered (no approved trade)';

  if (tradeApproved) {
    const window14 = candles.slice(-14);
    const highestHigh = Math.max(...window14.map((c) => c.high));
    const lowestLow = Math.min(...window14.map((c) => c.low));
    const currentAtr = highestHigh - lowestLow;

    if (paEval.signal === 'BUY') {
      stopLoss = lastPrice - currentAtr * 1.5;
      takeProfit = lastPrice + currentAtr * 2.0;
    } else {
      stopLoss = lastPrice + currentAtr * 1.5;
      takeProfit = lastPrice - currentAtr * 2.0;
    }

    if (notifyTelegram) {
      const msg = [
        '🚨 *TRADE APPROVED* 🚨',
        '',
        `Action: ${paEval.signal}`,
        `Entry: $${lastPrice.toFixed(2)}`,
        `Stop Loss: $${stopLoss.toFixed(2)}`,
        `Take Profit: $${takeProfit.toFixed(2)}`,
        '',
        `PA: ${paEval.reason}`,
        `Sent: ${sentEval.reason}`,
      ].join('\n');

      const tgResult = await sendTelegram(msg);
      telegramSent = tgResult.sent;
      telegramStatus = tgResult.sent ? 'Sent to Telegram' : tgResult.reason ?? 'Failed';
    } else {
      telegramStatus = 'Skipped (dry run)';
    }
  }

  return {
    checkedAt: new Date().toISOString(),
    symbol: dataAgent.symbol,
    price: lastPrice,
    fundingRate,
    fundingSource,
    priceAction: {
      signal: paEval.signal,
      reason: paEval.reason,
      ema21: paEval.ema21,
      closePosition: paEval.closePosition,
    },
    sentiment: {
      signal: sentEval.signal,
      reason: sentEval.reason,
    },
    riskManager: {
      veto: riskEval.veto,
      reason: riskEval.reason,
    },
    tradeApproved,
    stopLoss,
    takeProfit,
    telegramSent,
    telegramStatus,
  };
}
