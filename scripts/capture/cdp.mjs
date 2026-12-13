// Drive the installed Chrome, headless, over the DevTools protocol. No packages needed (Node 22+).
import { spawn } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const CHROME = process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
export const sleep = ms => new Promise(r => setTimeout(r, ms));

export async function open(width, height, scale) {
  const profile = mkdtempSync(join(tmpdir(), 'video-chrome-'));
  const chrome = spawn(CHROME, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
    '--hide-scrollbars', '--allow-file-access-from-files', '--no-first-run', 'about:blank']);
  const port = await new Promise((resolve, reject) => {
    chrome.stderr.on('data', d => { const m = String(d).match(/127\.0\.0\.1:(\d+)\//); if (m) resolve(m[1]); });
    chrome.on('exit', () => reject(new Error('chrome exited')));
  });
  const target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page');
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise(r => ws.addEventListener('open', r));
  let id = 0; const waiting = new Map();
  ws.addEventListener('message', m => {
    const msg = JSON.parse(m.data), w = waiting.get(msg.id);
    if (!w) return;
    waiting.delete(msg.id);
    msg.error ? w.reject(new Error(msg.error.message)) : w.resolve(msg.result);
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    waiting.set(++id, { resolve, reject }); ws.send(JSON.stringify({ id, method, params }));
  });
  await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: scale, mobile: false });
  const evaluate = async expression => {
    const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  };
  const shot = async (quality = 92) =>
    Buffer.from((await send('Page.captureScreenshot', { format: 'jpeg', quality })).data, 'base64');
  const goto = async url => {
    await send('Page.navigate', { url });
    for (let i = 0; i < 100; i++) {
      await sleep(100);
      if (await evaluate(`location.href !== 'about:blank' && document.readyState === 'complete'`)) return;
    }
    throw new Error(`timed out loading ${url}`);
  };
  return { send, evaluate, shot, goto, close: () => chrome.kill() };
}
