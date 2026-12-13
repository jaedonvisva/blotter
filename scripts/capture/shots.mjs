// Screenshots of the running dashboard: node scripts/capture/shots.mjs <url> <outdir> <prefix>
import { writeFileSync } from 'node:fs';
import { open, sleep } from './cdp.mjs';

const [url, out, name] = process.argv.slice(2);
const page = await open(1440, 1500, 1.5);
const save = async file => { await sleep(1800); writeFileSync(`${out}/${name}_${file}.jpg`, await page.shot(92)); };
await page.goto(url + '/'); await save('overview');
await page.goto(url + '/incidents'); await save('incidents');
const links = await page.evaluate(`[...document.querySelectorAll('a')].map(a => a.getAttribute('href')).filter(h => /incidents\\/\\d+/.test(h))`);
if (links.length) { await page.goto(url + links[links.length - 1]); await save('incident'); }
page.close();
process.exit(0);
