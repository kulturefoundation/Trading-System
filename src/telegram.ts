export interface TelegramResult {
  sent: boolean;
  reason?: string;
}

export async function sendTelegram(message: string): Promise<TelegramResult> {
  const token = process.env.TELEGRAM_TOKEN;
  const chatId = process.env.TELEGRAM_CHAT_ID;

  if (!token || !chatId) {
    return { sent: false, reason: 'Missing TELEGRAM_TOKEN or TELEGRAM_CHAT_ID in environment' };
  }

  const url = `https://api.telegram.org/bot${token}/sendMessage`;
  const payload = {
    chat_id: chatId,
    text: message,
    parse_mode: 'Markdown',
  };

  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });

    if (!response.ok) {
      const text = await response.text();
      console.error(`Telegram Error: ${text}`);
      return { sent: false, reason: `HTTP ${response.status}: ${text}` };
    }

    return { sent: true };
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    console.error(`Failed to send Telegram message: ${msg}`);
    return { sent: false, reason: msg };
  }
}
