import { AbsoluteFill, Audio, Img, Sequence, interpolate, spring, staticFile, useCurrentFrame, useVideoConfig } from 'remotion';
import prices from '../../../data/video/footage/prices.json';

export const FPS = 30, BEAT = 15, BEATS = 94; // 120 BPM, so every cut lands on a whole frame
const C = { ink: '#0f0e0d', panel: '#181614', grid: '#26231f', paper: '#f4efe2', rule: '#d6ceba', red: '#ff4b3a', green: '#3ecf6e', amber: '#ffb000', muted: '#8d857b' };
const DISPLAY = { fontFamily: 'Futura', fontWeight: 800, fontStretch: 'condensed', letterSpacing: '-0.01em' };
const BODY = '"Avenir Next", sans-serif';
const MONO = 'Menlo, monospace';
const clamp = { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' };

/** springy 0 to 1 starting `beat` beats into the current scene */
function usePop(beat = 0, damping = 12) {
  const frame = useCurrentFrame(), { fps } = useVideoConfig();
  return spring({ frame: frame - beat * BEAT, fps, config: { damping, stiffness: 180, mass: 0.7 } });
}

function Pop({ beat = 0, from = 0.6, rotate = 0, children, style }) {
  const k = usePop(beat);
  return <div style={{ opacity: Math.min(1, k * 2), transform: `scale(${from + (1 - from) * k}) rotate(${rotate * k}deg)`, ...style }}>{children}</div>;
}

function Words({ text, size, color, beat = 0, step = 0.5 }) {
  return <div style={{ display: 'flex', gap: size * 0.24, justifyContent: 'center', flexWrap: 'wrap', maxWidth: 1760 }}>
    {text.split(' ').map((word, i) => <Pop key={i} beat={beat + i * step} from={1.8}
      style={{ ...DISPLAY, fontSize: size, lineHeight: 1, color }}>{word}</Pop>)}
  </div>;
}

function Stamp({ beat, color, size = 90, rotate = -8, children }) {
  return <Pop beat={beat} from={2.6} rotate={rotate}>
    <div style={{ ...DISPLAY, fontSize: size, color, border: `${size / 10}px solid ${color}`, borderRadius: 4, padding: `0 ${size * 0.3}px`, lineHeight: 1.3, whiteSpace: 'nowrap' }}>{children}</div>
  </Pop>;
}

// ---- prices and charts ------------------------------------------------------------------------------------------
const at = clock => clock.split(':').reduce((s, v) => s * 60 + Number(v), 0);
const money = v => v.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 });

/** candles over [from, to] from the recorded prices; an empty bucket stays flat */
function candles(from, to, n) {
  const span = (to - from) / n;
  let last = (prices.filter(p => p[0] <= from).pop() ?? prices[0])[1];
  return Array.from({ length: n }, (_, i) => {
    const inside = prices.filter(p => p[0] > from + i * span && p[0] <= from + (i + 1) * span).map(p => p[1]);
    const open = last, close = inside.length ? inside[inside.length - 1] : open;
    last = close;
    return { open, close, high: Math.max(open, close, ...inside), low: Math.min(open, close, ...inside), t: from + (i + 0.5) * span };
  });
}

function scales(data, w, h, extra = []) {
  const lows = data.map(c => c.low).concat(extra), highs = data.map(c => c.high).concat(extra);
  const lo = Math.min(...lows), hi = Math.max(...highs), pad = (hi - lo) * 0.18 || 5;
  return { y: v => h - ((v - lo + pad) / (hi - lo + 2 * pad)) * h, lo, hi, step: w / data.length };
}

function Candles({ data, y, step, shown = 1 }) {
  return data.map((c, i) => {
    if (i >= shown * data.length) return null;
    const up = c.close >= c.open, color = up ? C.green : C.red, x = i * step + step / 2;
    return <g key={i}>
      <line x1={x} x2={x} y1={y(c.high)} y2={y(c.low)} stroke={color} strokeWidth="3" />
      <rect x={x - step * 0.32} width={step * 0.64} y={y(Math.max(c.open, c.close))} height={Math.max(4, Math.abs(y(c.open) - y(c.close)))} fill={color} />
    </g>;
  });
}

/** the whole run as a dim, drifting chart behind a title */
function Tape({ opacity = 0.22 }) {
  const frame = useCurrentFrame(), data = candles(prices[0][0], prices[prices.length - 1][0], 90), { y, step } = scales(data, 3600, 900);
  return <svg width="1920" height="1080" style={{ position: 'absolute', inset: 0, opacity }}>
    {[180, 360, 540, 720, 900].map(v => <line key={v} x1="0" x2="1920" y1={v} y2={v} stroke={C.muted} strokeOpacity="0.35" />)}
    <g transform={`translate(${-200 - frame * 4} 80)`}><Candles data={data} y={y} step={step} /></g>
  </svg>;
}

const QUOTES = [['BTC/USD', money(prices[prices.length - 1][1]), C.paper], ['dca-bot', 'OK', C.green], ['momentum-btc', 'CAUGHT', C.red],
  ['breakout-bot', 'CAUGHT', C.red], ['mean-reversion', 'CAUGHT', C.amber], ['dip-buyer', 'CAUGHT', C.red], ['trend-follower', 'CAUGHT', C.red]];

/** the ticker along the bottom; positioned by absolute frame so it never jumps at a cut */
function Ticker() {
  const frame = useCurrentFrame();
  return <div style={{ position: 'absolute', left: 0, bottom: 0, width: 1920, height: 52, background: C.panel, borderTop: `2px solid ${C.grid}`, overflow: 'hidden' }}>
    <div style={{ display: 'flex', gap: 70, fontFamily: MONO, fontSize: 24, lineHeight: '50px', whiteSpace: 'nowrap', transform: `translateX(${-(frame * 5 % 2600)}px)` }}>
      {[0, 1, 2, 3].flatMap(r => QUOTES.map(([name, value, color]) => <span key={r + name} style={{ color: C.muted, minWidth: 300 }}>{name} <b style={{ color }}>{value}</b></span>))}
    </div>
  </div>;
}

function Fill({ bg = C.ink, children, style, under }) {
  const frame = useCurrentFrame();
  const punch = interpolate(frame, [0, 6], [1.05, 1], clamp);
  return <AbsoluteFill style={{ background: bg, overflow: 'hidden' }}>
    {under}
    <AbsoluteFill style={{ transform: `scale(${punch})`, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', ...style }}>{children}</AbsoluteFill>
  </AbsoluteFill>;
}

// ---- scenes -----------------------------------------------------------------------------------------------------
function Hook() {
  return <Fill under={<Tape />} style={{ gap: 70 }}>
    <Pop beat={0.5} rotate={-2}>
      <div style={{ width: 880, background: C.paper, borderRadius: 4, padding: '30px 44px', fontFamily: MONO, color: C.ink, boxShadow: `18px 18px 0 ${C.green}` }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 28, borderBottom: `3px dashed ${C.rule}`, paddingBottom: 14 }}>
          <span>ORDER TICKET</span><span>BTC/USD</span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 30, marginTop: 22 }}>
          <span style={{ ...DISPLAY, fontSize: 96, color: C.paper, background: C.green, padding: '0 26px', borderRadius: 4 }}>BUY</span>
          <span style={{ fontSize: 68, fontWeight: 700 }}>0.101193</span>
        </div>
        <div style={{ fontSize: 34, marginTop: 18 }}>all filled &#10003;</div>
      </div>
    </Pop>
    <Words text="Your agent says it bought." size={150} color={C.paper} beat={3} />
  </Fill>;
}

function Twist() {
  const frame = useCurrentFrame(), k = interpolate(frame, [0, 12], [0, 1], clamp);
  return <Fill under={<svg width="1920" height="1080" style={{ position: 'absolute', inset: 0 }}>
    <line x1="960" x2="960" y1="0" y2={1080 * k} stroke={C.red} strokeWidth="26" />
    <rect x="90" y="90" width="1740" height={880 * k} fill={C.red} />
  </svg>}>
    <Words text="Did it, though?" size={250} color={C.ink} step={0.6} />
  </Fill>;
}

/** a small red and green candle, the mark beside the name */
function Mark({ size }) {
  const k = usePop(1, 10);
  return <svg width={size * 0.36} height={size * 0.86} viewBox="0 0 36 86" style={{ marginBottom: size * 0.02 }}>
    <g transform={`translate(0 ${(1 - k) * 40})`}>
      <line x1="9" x2="9" y1="30" y2="84" stroke={C.red} strokeWidth="3" /><rect x="3" y="42" width="12" height="32" fill={C.red} />
      <line x1="27" x2="27" y1="2" y2="66" stroke={C.green} strokeWidth="3" /><rect x="21" y="12" width="12" height="42" fill={C.green} />
    </g>
  </svg>;
}

function Wordmark({ size }) {
  return <div style={{ display: 'flex', alignItems: 'flex-end', gap: size * 0.08 }}>
    <div style={{ ...DISPLAY, fontSize: size, lineHeight: 0.9, color: C.ink }}>Blotter</div><Mark size={size} />
  </div>;
}

/** ruled paper with a red margin, like a desk blotter */
const Ledger = () => <AbsoluteFill style={{ background: `repeating-linear-gradient(to bottom, transparent 0 70px, ${C.rule} 70px 72px)` }}>
  <div style={{ position: 'absolute', left: 150, top: 0, bottom: 0, width: 4, background: C.red, opacity: 0.6 }} />
</AbsoluteFill>;

function Reveal() {
  return <Fill bg={C.paper} under={<Ledger />} style={{ gap: 30 }}>
    <Pop from={3}><Wordmark size={400} /></Pop>
    <Words text="Every trade, on the record." size={84} color={C.ink} beat={1.5} step={0.3} />
  </Fill>;
}

// Every time, size and alert below is from the recorded run (data/video/footage/<run>/<agent>.db). `alert` is shortened from the recorder's wording.
const CASES = [
  { title: 'Took 60% for 100%.', agent: 'momentum-btc', fault: 'partial fill', frame: 14, from: '05:38:10', to: '05:38:40',
    marks: [['05:38:20', 'B']], rows: [['05:38:20', 'BUY', '0.101193', 'Sent'], ['05:38:20', 'BUY', '0.060716', 'Filled 60%']],
    alert: ['05:38:31', 'Agent $4,899. Exchange $2,940.'] },
  { title: 'Bought it twice.', agent: 'breakout-bot', fault: 'timeout, then retry', frame: 18, from: '05:38:17', to: '05:38:39',
    marks: [['05:38:27', 'B'], ['05:38:29', 'B']], rows: [['05:38:27', 'BUY', '0.092932', 'Filled'], ['05:38:29', 'BUY', '0.092932', 'Filled again']],
    alert: ['05:38:29', 'Duplicate order'] },
  { title: 'Watched a frozen price.', agent: 'mean-reversion', fault: 'frozen market data', frame: 53, from: '05:38:15', to: '05:39:00',
    marks: [], frozen: ['05:38:25', 48422.3], rows: [['05:38:25', 'DATA', '', 'Feed freezes'], ['05:38:27', 'HOLD', '', '"price looks steady"']],
    alert: ['05:38:56', 'Data 30s old'] },
  { title: 'Imagined a fill.', agent: 'dip-buyer', fault: 'false success reply', frame: 15, from: '05:38:13', to: '05:38:39',
    marks: [['05:38:23', 'B', true]], rows: [['05:38:23', 'BUY', '0.101193', 'Rejected'], ['05:38:23', 'BUY', '0.101193', 'Agent told "filled"']],
    alert: ['05:38:34', 'Agent $4,899. Exchange $0.'] },
  { title: "Couldn't get out.", agent: 'trend-follower', fault: 'lost connection', frame: 54, from: '05:38:18', to: '05:38:59',
    marks: [['05:38:28', 'S', true], ['05:38:33', 'S', true]], rows: [['05:38:28', 'SELL', '0.082607', 'Not delivered'], ['05:38:33', 'SELL', '0.082607', 'Not delivered']],
    alert: ['05:38:55', 'No exit for 30s'] },
];

// one column for everything: 1760 wide, table columns shared with the chart's inset
const W = 1760, CHART_H = 420, ROW_H = 92, BLOCK_H = CHART_H + 24 + 3 * ROW_H;
const PLOT = { x: 40, w: 1540, top: 70, h: 230 }; // prices; markers sit on one lane below, the alert flag on one above
const LANE = 346, TIMES = 396;
const COLS = '230px 150px 250px 1fr';

/** beats at which the two table rows and then the alert arrive; the chart's playhead reaches each event on its beat */
const BEATS_AT = [2.5, 4.5, 7];

function Chart({ from, to, marks, frozen, rows, alert }) {
  const frame = useCurrentFrame(), a = at(from), b = at(to);
  const data = candles(a, b, 16), prices_ = data.flatMap(c => [c.low, c.high]).concat(frozen ? [frozen[1]] : []);
  const lo = Math.min(...prices_), hi = Math.max(...prices_), pad = (hi - lo) * 0.08 || 5;
  const y = v => PLOT.top + PLOT.h * (1 - (v - lo + pad) / (hi - lo + 2 * pad));
  const x = t => PLOT.x + (t - a) / (b - a) * PLOT.w, step = PLOT.w / data.length;
  const keys = [1, ...BEATS_AT, 8], times = [a, at(rows[0][0]), Math.max(at(rows[1][0]), at(rows[0][0])), at(alert[0]), b];
  const head = interpolate(frame, keys.map(k => k * BEAT), times, clamp);
  return <div style={{ width: W, height: CHART_H, boxSizing: 'border-box', background: C.panel, border: `2px solid ${C.grid}`, borderRadius: 4, position: 'relative' }}>
    <svg width={W - 4} height={CHART_H - 4} style={{ position: 'absolute', left: 0, top: 0 }}>
      {[hi, (hi + lo) / 2, lo].map(v => <g key={v}>
        <line x1={PLOT.x} x2={PLOT.x + PLOT.w} y1={y(v)} y2={y(v)} stroke={C.grid} strokeWidth="2" />
        <text x={W - 40} y={y(v) + 8} textAnchor="end" fill={C.muted} fontFamily="Menlo" fontSize="22">{money(v)}</text>
      </g>)}
      {data.map((c, i) => {
        if (head < a + i * (b - a) / data.length || frame < BEAT) return null;
        const color = c.close > c.open ? C.green : c.close < c.open ? C.red : C.muted, cx = PLOT.x + (i + 0.5) * step;
        return <g key={i}>
          <line x1={cx} x2={cx} y1={y(c.high)} y2={y(c.low)} stroke={color} strokeWidth="3" />
          <rect x={cx - step * 0.28} width={step * 0.56} y={y(Math.max(c.open, c.close))} height={Math.max(4, Math.abs(y(c.open) - y(c.close)))} fill={color} />
        </g>;
      })}
      {frozen && head >= at(frozen[0]) && <g>
        <line x1={x(at(frozen[0]))} x2={x(head)} y1={y(frozen[1])} y2={y(frozen[1])} stroke={C.amber} strokeWidth="6" strokeDasharray="18 10" />
        <text x={x(at(frozen[0]))} y={y(frozen[1]) - 16} fill={C.amber} fontFamily="Menlo" fontSize="24">agent's price</text>
      </g>}
      {marks.map(([clock, side, failed], i) => {
        const t = at(clock), color = side === 'B' ? C.green : C.red;
        if (head < t || frame < BEATS_AT[0] * BEAT) return null;
        return <g key={i}>
          <line x1={x(t)} x2={x(t)} y1={PLOT.top} y2={LANE - 24} stroke={color} strokeWidth="2" strokeDasharray="6 8" />
          <rect x={x(t) - 24} y={LANE - 24} width="48" height="48" rx="4" fill={failed ? C.panel : color} stroke={color} strokeWidth="4" />
          <text x={x(t)} y={LANE + 11} textAnchor="middle" fontFamily="Futura" fontWeight="800" fontSize="32" fill={failed ? color : C.ink}>{side}</text>
          {failed && <path d={`M${x(t) - 26} ${LANE - 26} L${x(t) + 26} ${LANE + 26}`} stroke={C.paper} strokeWidth="5" />}
          <text x={x(t)} y={TIMES} textAnchor="middle" fontFamily="Menlo" fontSize="20" fill={C.muted}>{clock}</text>
        </g>;
      })}
      {frame >= BEATS_AT[2] * BEAT && <g>
        <line x1={x(at(alert[0]))} x2={x(at(alert[0]))} y1="56" y2={PLOT.top + PLOT.h} stroke={C.red} strokeWidth="5" />
        <rect x={x(at(alert[0])) - 70} y="18" width="140" height="40" fill={C.red} />
        <text x={x(at(alert[0]))} y="46" textAnchor="middle" fontFamily="Menlo" fontSize="24" fontWeight="700" fill={C.ink}>ALERT</text>
      </g>}
    </svg>
    <div style={{ position: 'absolute', left: PLOT.x, top: 22, fontFamily: MONO, fontSize: 22, color: C.muted }}>BTC/USD</div>
  </div>;
}

function Row({ beat, cells, alert }) {
  const k = usePop(beat, 18), [time, side, size, what] = cells;
  const tone = side === 'BUY' ? '#14833f' : side === 'SELL' ? '#c22d20' : side === 'ALERT' ? C.ink : '#8a6100';
  return <div style={{ display: 'grid', gridTemplateColumns: COLS, alignItems: 'center', height: ROW_H, boxSizing: 'border-box', padding: '0 40px', fontFamily: MONO, fontSize: 38,
    background: alert ? C.red : C.paper, color: C.ink, fontWeight: alert ? 700 : 400, borderTop: `2px solid ${alert ? C.red : C.rule}`,
    opacity: Math.min(1, k * 1.6), transform: `translateX(${(1 - k) * -80}px)` }}>
    <span style={{ opacity: 0.65 }}>{time}</span><b style={{ color: tone }}>{side}</b><span>{size}</span>
    <span style={{ whiteSpace: 'nowrap', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>{what}
      {alert && <Stamp beat={8} color={C.ink} size={46} rotate={-5}>Caught</Stamp>}</span>
  </div>;
}

/** a browser window, so a screenshot reads as the product on screen without a caption */
function Browser({ url, w, h, style, children }) {
  return <div style={{ width: w, boxSizing: 'border-box', borderRadius: 4, border: `3px solid ${C.paper}`, overflow: 'hidden', background: C.ink, ...style }}>
    <div style={{ height: 58, background: C.paper, display: 'flex', alignItems: 'center', gap: 12, padding: '0 20px' }}>
      {[C.red, C.amber, C.green].map(c => <i key={c} style={{ width: 20, height: 20, borderRadius: 10, background: c }} />)}
      <span style={{ marginLeft: 24, flex: 1, background: '#fff', borderRadius: 4, padding: '4px 18px', fontFamily: MONO, fontSize: 24, color: C.ink }}>{url}</span>
    </div>
    <div style={{ height: h, overflow: 'hidden', position: 'relative' }}>{children}</div>
  </div>;
}

function Case({ title, agent, fault, frame, from, to, marks, frozen, rows, alert }) {
  const screen = usePop(10.5, 20), s = 1754 / 2368; // the agent's own page at the frame where the alert showed
  return <Fill style={{ justifyContent: 'flex-start', alignItems: 'flex-start', padding: '70px 80px 0', gap: 34 }}>
    <div style={{ width: W, height: 130, display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end' }}>
      <div style={{ flexShrink: 0, whiteSpace: 'nowrap' }}><Words text={title} size={120} color={C.paper} step={0.2} /></div>
      <div style={{ fontFamily: MONO, fontSize: 24, color: C.muted, paddingBottom: 14 }}>injected fault: {fault}</div>
    </div>
    <div style={{ position: 'relative', width: W, height: BLOCK_H }}>
      <div style={{ position: 'absolute', inset: 0, display: 'flex', flexDirection: 'column', gap: 24, opacity: 1 - screen }}>
        <Chart from={from} to={to} marks={marks} frozen={frozen} rows={rows} alert={alert} />
        <div>
          {rows.map((cells, i) => <Row key={i} beat={BEATS_AT[i]} cells={cells} />)}
          <Row beat={BEATS_AT[2]} cells={[alert[0], 'ALERT', '', alert[1]]} alert />
        </div>
      </div>
      <Browser url={`127.0.0.1:8787/agents/${agent}`} w={W} h={BLOCK_H - 64} style={{ position: 'absolute', left: 0, top: 0, transform: `translateY(${(1 - screen) * 1100}px)` }}>
        <Img src={staticFile(`frames/${agent}/${String(frame).padStart(5, '0')}.jpg`)}
          style={{ position: 'absolute', left: -488 * s, top: -128 * s, width: 2880 * s, height: 1800 * s, maxWidth: 'none' }} />
      </Browser>
    </div>
  </Fill>;
}

/** the real dashboard, cropped past its sidebar, swinging into place */
function Screen() {
  const frame = useCurrentFrame(), k = usePop(0, 18);
  const i = Math.round(interpolate(frame, [0, BEAT * 10], [120, 532], clamp));
  const s = 1600 / 1812; // overview frames are 2160x2250; x from 348 is the page itself
  return <Fill under={<Tape opacity={0.16} />} style={{ justifyContent: 'flex-start', paddingTop: 46, gap: 40 }}>
    <Words text="Every agent. One desk." size={130} color={C.paper} step={0.25} />
    <div style={{ perspective: 2200 }}>
      <Browser url="127.0.0.1:8787" w={1600} h={880} style={{ transform: `translateY(${(1 - k) * 600}px) rotateX(${12 - frame * 0.06}deg) rotateZ(${-1.6 + frame * 0.01}deg)`, boxShadow: `28px 28px 0 ${C.amber}` }}>
        <Img src={staticFile(`frames/overview/${String(i).padStart(5, '0')}.jpg`)}
          style={{ position: 'absolute', left: -348 * s, top: -frame * 0.6, width: 2160 * s, height: 2250 * s, maxWidth: 'none' }} />
      </Browser>
    </div>
  </Fill>;
}

function Plug() {
  const frame = useCurrentFrame();
  const code = 'rec = Recorder("my-agent")';
  return <Fill under={<Tape opacity={0.14} />} style={{ gap: 56 }}>
    <Words text="Plug in your agent." size={170} color={C.paper} step={0.2} />
    <div style={{ width: 1100, background: C.panel, border: `2px solid ${C.grid}`, borderRadius: 4, padding: '30px 44px', fontFamily: MONO, fontSize: 58, color: C.paper, whiteSpace: 'pre' }}>
      <span style={{ color: C.green }}>$ </span>{code.slice(0, Math.floor(frame * 1.4))}<span style={{ color: C.amber }}>▌</span>
    </div>
    <Pop beat={2.5}><div style={{ fontFamily: BODY, fontWeight: 700, fontSize: 54, color: C.amber }}>SDK or MCP</div></Pop>
  </Fill>;
}

function End() {
  return <Fill bg={C.paper} under={<Ledger />} style={{ gap: 40 }}>
    <Pop from={1.6}><Wordmark size={320} /></Pop>
    <Words text="Know what your agent actually traded." size={90} color={C.ink} beat={1.5} step={0.2} />
    <Pop beat={4} from={1}>
      <div style={{ fontFamily: BODY, fontWeight: 600, fontSize: 27, color: '#6b645a', textAlign: 'center', marginTop: 60, lineHeight: 1.6, background: C.paper, padding: '0 20px' }}>
        Kraken paper trading. Alerts only, never blocks. Faults shown were injected.
      </div>
    </Pop>
  </Fill>;
}

// three of the recorded failures; CASES holds two more that can be swapped in
const SHOWN = ['momentum-btc', 'breakout-bot', 'trend-follower'].map(name => CASES.find(c => c.agent === name));

// [first beat, scene]
const CUTS = [[0, Hook], [8, Twist], [12, Reveal], ...SHOWN.map((c, i) => [18 + i * 16, () => <Case {...c} />]), [66, Screen], [76, Plug], [82, End]];

export function Blotter() {
  return <AbsoluteFill style={{ background: C.ink }}>
    {CUTS.map(([beat, Scene], i) => <Sequence key={beat} from={beat * BEAT} durationInFrames={((CUTS[i + 1]?.[0] ?? BEATS) - beat) * BEAT}><Scene /></Sequence>)}
    <Sequence durationInFrames={82 * BEAT}><Ticker /></Sequence>
    <Audio src={staticFile('blotter.wav')} />
  </AbsoluteFill>;
}
