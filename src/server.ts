import 'dotenv/config';
import express, { type Request, type Response } from 'express';
import path from 'node:path';
import { runWarRoom, type WarRoomRunResult } from './warRoom.js';
import { checkScalperOnce, getSignals, type ScalperSnapshot } from './signalRunner.js';

const app = express();
const PORT = 3000;
const HOST = '0.0.0.0';

app.use(express.json());
app.use(express.static(path.resolve(process.cwd(), 'public')));

let latestWarRoom: WarRoomRunResult | null = null;
let latestScalper: ScalperSnapshot | null = null;
let scalperWatcherTimer: NodeJS.Timeout | null = null;
let lastScalperError: string | null = null;

app.get('/api/health', (_req: Request, res: Response) => {
  res.json({
    status: 'ok',
    symbol: 'BTCUSDT',
    telegramConfigured: Boolean(process.env.TELEGRAM_TOKEN && process.env.TELEGRAM_CHAT_ID),
    scalperWatcherActive: scalperWatcherTimer !== null,
  });
});

app.get('/api/signals', (_req: Request, res: Response) => {
  res.json({ signals: getSignals() });
});

app.get('/api/war-room', (_req: Request, res: Response) => {
  res.json({ result: latestWarRoom });
});

app.post('/api/war-room/run', async (req: Request, res: Response) => {
  try {
    const notify = req.body?.notifyTelegram !== false;
    latestWarRoom = await runWarRoom(notify);
    res.json({ result: latestWarRoom });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    res.status(502).json({ error: message });
  }
});

app.get('/api/scalper', (_req: Request, res: Response) => {
  res.json({
    watcherActive: scalperWatcherTimer !== null,
    snapshot: latestScalper,
    lastError: lastScalperError,
  });
});

app.post('/api/scalper/run', async (req: Request, res: Response) => {
  try {
    const notify = req.body?.notifyTelegram !== false;
    latestScalper = await checkScalperOnce(notify, true);
    lastScalperError = null;
    res.json({
      watcherActive: scalperWatcherTimer !== null,
      snapshot: latestScalper,
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    lastScalperError = message;
    res.status(502).json({ error: message });
  }
});

app.post('/api/scalper/toggle', (req: Request, res: Response) => {
  const shouldStart =
    typeof req.body?.active === 'boolean' ? req.body.active : scalperWatcherTimer === null;

  if (shouldStart && !scalperWatcherTimer) {
    const tick = async () => {
      try {
        latestScalper = await checkScalperOnce(true, false);
        lastScalperError = null;
      } catch (err) {
        lastScalperError = err instanceof Error ? err.message : String(err);
      }
    };
    void tick();
    scalperWatcherTimer = setInterval(tick, 5000);
  } else if (!shouldStart && scalperWatcherTimer) {
    clearInterval(scalperWatcherTimer);
    scalperWatcherTimer = null;
  }

  res.json({
    watcherActive: scalperWatcherTimer !== null,
    snapshot: latestScalper,
    lastError: lastScalperError,
  });
});

app.get('/', (_req: Request, res: Response) => {
  res.sendFile(path.resolve(process.cwd(), 'public', 'index.html'));
});

app.listen(PORT, HOST, () => {
  console.log(`Trading System listening on http://${HOST}:${PORT}`);
});
