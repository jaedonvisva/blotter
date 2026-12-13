// Film several agents on one recorder, on real Kraken paper. Needs Ollama with qwen3-4b-4k for the local-model agent.
//   node scripts/capture/capture.mjs     (footage for video/)
import { spawn } from 'node:child_process';
import { mkdirSync, openSync, writeFileSync } from 'node:fs';
import { open, sleep } from './cdp.mjs';

const out = process.env.TAV_FOOTAGE ?? 'data/video/footage', port = 8801, url = `http://127.0.0.1:${port}`;
const stamp = new Date().toISOString().slice(5, 19).replace(/\D/g, '');
const AGENTS = { 'dca-bot': null, 'momentum-btc': 'F1', 'mean-reversion': 'F2', 'breakout-bot': 'F3', 'dip-buyer': 'F4',
                 'trend-follower': 'F5', 'swing-trader': 'F6', 'desk-assistant': 'MCP', 'qwen-trader': 'LLM' };
const ids = Object.keys(AGENTS);
mkdirSync(`${out}/${stamp}`, { recursive: true });
for (const d of ['overview', ...ids]) mkdirSync(`${out}/frames/${d}`, { recursive: true });
writeFileSync(`${out}/${stamp}/fleet.yaml`, 'agents:\n' + ids.map(a => `  - id: ${a}\n    workspace: demo-${stamp}-${a}\n`).join(''));

const logFile = name => openSync(`${out}/${stamp}/${name}.log`, 'w');
const run = (cmd, args, name, env = {}) => {
  const fd = logFile(name), p = spawn(cmd, args, { stdio: ['ignore', fd, fd], env: { ...process.env, ...env } });
  p.finished = new Promise(r => p.on('exit', r));
  return p;
};
const server = run('.venv/bin/tav', ['serve', '--allow-faults', '--fleet', `${out}/${stamp}/fleet.yaml`, '--data-dir', `${out}/${stamp}`, '--port', String(port)], 'server');
process.on('exit', () => server.kill());
for (let i = 0; ; i++) {
  await sleep(1000);
  try { const s = await (await fetch(url + '/api/status')).json();
        if (Object.values(s.agents).every(a => a.venue_reachable)) break; } catch {}
  if (i > 120) throw new Error('recorder never became ready');
}
console.log('recorder ready with', ids.length, 'agents');

const overview = await open(1440, 1500, 1.5);
const pages = {};
for (const id of ids) { pages[id] = await open(1440, 900, 2); await pages[id].goto(`${url}/agents/${id}`); }
await overview.goto(url + '/'); await sleep(3000);
writeFileSync(`${out}/overview_before.jpg`, await overview.shot(92));

const jobs = [];
for (const [id, plan] of Object.entries(AGENTS)) {
  if (plan === null) jobs.push(run('.venv/bin/tav', ['agent', '--agent-id', id, '--url', url, '--duration', '165', '--interval', '5'], id));
  else if (plan === 'LLM') jobs.push(run('.venv/bin/tav', ['agent', '--llm', '--agent-id', id, '--url', url, '--duration', '150', '--interval', '4'], id,
    { TAV_LLM_BASE_URL: 'http://127.0.0.1:11434/v1', TAV_LLM_MODEL: 'qwen3-4b-4k', TAV_LLM_TIMEOUT: '90', TAV_LLM_REASONING_EFFORT: 'none' }));
  else if (plan === 'MCP') jobs.push(run('.venv/bin/python', ['-c',
    `import sys, asyncio; sys.path.insert(0, 'scripts'); from fleet_acceptance import mcp_only; asyncio.run(mcp_only('${url}', '${id}', 'MCP-F1'))`], id));
  else jobs.push(run('.venv/bin/tav', ['scenario', plan, '--agent-id', id, '--url', url], id));
  await sleep(1200);
}

const frames = { overview: [], ...Object.fromEntries(ids.map(i => [i, []])) };
const start = Date.now(), now = () => (Date.now() - start) / 1000;
let running = true;
Promise.all(jobs.map(j => j.finished)).then(async codes => { console.log('agents finished', codes); await sleep(6000); running = false; });
const save = async (name, page, extra) => {
  const t = now(), n = frames[name].length;
  writeFileSync(`${out}/frames/${name}/${String(n).padStart(5, '0')}.jpg`, await page.shot(86));
  frames[name].push({ t, ...extra });
};
const STATE = `(() => { const q = s => document.querySelector(s);
  return { alerts: Number(q('[data-region=head] .stats > div:nth-child(3) b')?.innerText ?? 0),
           headline: q('[data-region=now] .headline')?.innerText ?? '',
           bottom: (q('[data-region=now]')?.getBoundingClientRect().bottom ?? 430) + scrollY }; })()`;
const film = async (name, page, every, state) => {
  while (running) { await save(name, page, state ? await page.evaluate(state) : {}); await sleep(every); }
};
await Promise.all([film('overview', overview, 250), ...ids.map(id => film(id, pages[id], 700, STATE))]);
console.log('filmed', frames.overview.length, 'overview frames');

// stills of the evidence
writeFileSync(`${out}/overview_after.jpg`, await overview.shot(93));
const rect = `e => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map(v => v * 2); }`;
const still = async (name, path, find) => {
  const page = pages['dca-bot'];
  await page.goto(url + path); await sleep(1800);
  const box = find ? await page.evaluate(`(() => { const e = ${find}; if (!e) return null; e.scrollIntoView({ block: 'center' }); return (${rect})(e); })()`) : null;
  await sleep(300);
  writeFileSync(`${out}/${name}.jpg`, await page.shot(93));
  return box;
};
const boxes = {};
await pages['dca-bot'].goto(url + '/incidents'); await sleep(1500);
const links = await pages['dca-bot'].evaluate(`[...document.querySelectorAll('a')].map(a => a.getAttribute('href')).filter(h => /incidents\\/\\d+/.test(h))`);
await still('incidents', '/incidents');
boxes.chain = await still('chain', links.find(h => h.includes('swing-trader')), `document.querySelector('.chain')`);
boxes.block = await still('block', '/agents/momentum-btc?show=trades', `[...document.querySelectorAll('.block')].reverse().find(b => b.querySelector('.flow'))`);
boxes.model = await still('model', '/agents/qwen-trader?show=trades', `[...document.querySelectorAll('.block')].find(b => b.querySelector('.modelline'))`)
  ?? await still('model', '/agents/qwen-trader', `[...document.querySelectorAll('.block')].find(b => b.querySelector('.modelline'))`);
await still('raw', '/agents/swing-trader/raw?limit=14');
await still('healthy', '/agents/dca-bot');
const status = await (await fetch(url + '/api/telemetry')).json();
writeFileSync(`${out}/meta.json`, JSON.stringify({ stamp, frames, boxes, status }, null, 1));
for (const p of [overview, ...Object.values(pages)]) p.close();
server.kill(); process.exit(0);
