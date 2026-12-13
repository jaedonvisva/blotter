// The pitch, in two lengths. A line wipes across what the agent says and leaves what happened.
// Screenshots are real; the incident and its alert come from data/video/footage/watch/.
import { AbsoluteFill, Audio, Easing, Img, Sequence, interpolate, spring, staticFile, useCurrentFrame, useVideoConfig } from 'remotion';
import run from '../../../data/video/footage/watch/watch.json';

const SIGNAL = '#ff5a36', NIGHT = '#08090c', PAGE = '#1b1917';
const VOICE = { fontFamily: '"Iowan Old Style", Palatino, serif', fontStyle: 'italic', fontWeight: 400, letterSpacing: '-0.02em' };
const FACT = { fontFamily: '"Helvetica Neue", Helvetica, sans-serif', fontWeight: 700, letterSpacing: '-0.045em' };
const TEXT = { fontFamily: '"Helvetica Neue", Helvetica, sans-serif' };
const MONO = 'Menlo, monospace';
const DAWN = ['#efe7ff', '#ffe6d8'], SKY = ['#ddf0ff', '#efe7ff'], SAND = ['#ffe6d8', '#fff2c9'];
const clamp = { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' };
const column = { display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center' };
const ENTER = 22; // frames a scene takes to slide up over the one before

/** eased 0 to 1 starting at `at` frames into the scene */
function useRise(at = 0, frames = 20) {
  const frame = useCurrentFrame(), { fps } = useVideoConfig();
  return spring({ frame: frame - at, fps, config: { damping: 200 }, durationInFrames: frames });
}

function Rise({ at, children, style }) {
  const k = useRise(at);
  return <div style={{ opacity: k, transform: `translateY(${(1 - k) * 40}px)`, ...style }}>{children}</div>;
}

const Page = ({ tint, children, style }) => <AbsoluteFill style={{ ...column, gap: 50, color: tint ? '#1d1a2b' : '#fff',
  background: tint ? `linear-gradient(135deg, ${tint[0]}, ${tint[1]})` : NIGHT, ...style }}>{children}</AbsoluteFill>;

function Claim({ says, did, why, tint, at, length }) {
  const frame = useCurrentFrame();
  const x = interpolate(frame, [at, at + 27], [-90, 1950], { ...clamp, easing: Easing.inOut(Easing.cubic) });
  const scale = `scale(${interpolate(frame, [0, length], [1, 1.04], clamp)})`;
  const size = text => Math.min(200, Math.round(3700 / text.length));
  return <AbsoluteFill>
    <Page tint={tint}>
      <div style={{ ...column, gap: 46, transform: scale }}>
        <div style={{ ...TEXT, display: 'flex', alignItems: 'center', gap: 20, background: '#ffffffcc', borderRadius: 60, padding: '14px 34px 14px 16px', fontSize: 36 }}>
          <span style={{ width: 56, height: 56, borderRadius: 28, background: 'linear-gradient(135deg, #7b5cff, #ff8a5c)' }} />your agent
        </div>
        <div style={{ ...VOICE, fontSize: size(says), lineHeight: 1.15, whiteSpace: 'nowrap' }}>{says}</div>
        <div style={{ height: 60 }} />
      </div>
    </Page>
    <Page style={{ clipPath: `inset(0 ${Math.max(0, 1920 - x)}px 0 0)` }}>
      <div style={{ ...column, gap: 46, transform: scale }}>
        <div style={{ height: 84 }} />
        <div style={{ ...FACT, fontSize: 230, lineHeight: 1.1, whiteSpace: 'nowrap' }}>{did}</div>
        <Rise at={at + 20} style={{ ...TEXT, display: 'flex', alignItems: 'center', gap: 20, height: 60, fontSize: 50, color: '#aeb3c2' }}>
          <span style={{ width: 20, height: 20, borderRadius: 10, background: SIGNAL }} />{why}
        </Rise>
      </div>
    </Page>
    {frame >= at && x < 1945 && <div style={{ position: 'absolute', top: 0, bottom: 0, left: x - 4, width: 8, background: SIGNAL, boxShadow: `0 0 60px 18px ${SIGNAL}88` }} />}
  </AbsoluteFill>;
}

const Title = ({ children, at = 6, size = 92 }) => <Rise at={at} style={{ ...FACT, fontSize: size, lineHeight: 1.1, textAlign: 'center' }}>{children}</Rise>;

/** a region [x, y, w, h] of a screenshot, `width` wide on screen; `pan` slides the view down it */
function Shot({ src, region: [x, y, w, h], width, height, pan = 0 }) {
  const s = width / w;
  return <div style={{ position: 'relative', width, height: height ?? h * s, overflow: 'hidden', borderRadius: 18, background: PAGE, border: '2px solid #2c2f3a', boxShadow: '0 40px 90px #000c' }}>
    <Img src={staticFile(src)} style={{ position: 'absolute', left: -x * s, top: -y * s - pan, width: 2160 * s, maxWidth: 'none' }} />
  </div>;
}

const TIMELINE = [388, 216, 1198, 448]; // the incident's timeline panel

function Record({ length }) {
  const frame = useCurrentFrame();
  return <Page style={{ gap: 56 }}>
    <Title size={76}>Blotter checks your agent against the exchange.</Title>
    <Rise at={14} style={{ transform: undefined }}>
      <div style={{ transform: `scale(${interpolate(frame, [0, length], [1, 1.035], clamp)})` }}><Shot src="watch/caught_incident.jpg" region={TIMELINE} width={1640} /></div>
    </Rise>
  </Page>;
}

function Name({ tagline }) {
  const frame = useCurrentFrame(), { fps } = useVideoConfig();
  const line = spring({ frame: frame - 16, fps, config: { damping: 16, mass: 0.6 } });
  return <Page style={{ gap: 44 }}>
    <div style={{ display: 'flex', alignItems: 'center', gap: 36 }}>
      <span style={{ width: 16, height: 250 * line, borderRadius: 8, background: SIGNAL, boxShadow: `0 0 60px 8px ${SIGNAL}77` }} />
      <span style={{ ...FACT, fontSize: 280, lineHeight: 1 }}>Blotter</span>
    </div>
    <Rise at={24} style={{ ...VOICE, fontSize: 72, color: '#c9cddb' }}>{tagline}</Rise>
  </Page>;
}

function Alerted() {
  const [wrong] = run.alerts;
  return <Page style={{ gap: 46 }}>
    <Title size={80}>When they disagree, you hear about it.</Title>
    <Rise at={20}>
      <div style={{ ...TEXT, width: 1180, display: 'flex', gap: 30, alignItems: 'center', background: '#f1f2f6', color: '#111', borderRadius: 30, padding: '28px 36px', boxShadow: '0 30px 70px #000c' }}>
        <span style={{ width: 16, height: 110, borderRadius: 8, background: SIGNAL, flexShrink: 0 }} />
        <div><div style={{ fontWeight: 700, fontSize: 36 }}>Blotter</div><div style={{ fontSize: 34, marginTop: 8, lineHeight: 1.35 }}>{wrong.summary}</div></div>
      </div>
    </Rise>
    <Rise at={60}><Shot src="watch/caught_incident.jpg" region={TIMELINE} width={1360} /></Rise>
  </Page>;
}

function Desk({ length }) {
  const frame = useCurrentFrame();
  return <Page style={{ gap: 46 }}>
    <Title>Every agent, in one place.</Title>
    <Rise at={14}>
      <div style={{ transform: `scale(${interpolate(frame, [0, length], [1, 1.035], clamp)})` }}><Shot src="overview_after.jpg" region={[388, 212, 1730, 920]} width={1640} /></div>
    </Rise>
  </Page>;
}

function Setup() {
  const frame = useCurrentFrame();
  let budget = Math.max(0, Math.floor((frame - 20) * 1.6));
  return <Page style={{ gap: 60 }}>
    <Title>Set up in two commands.</Title>
    <div style={{ width: 1440, borderRadius: 24, background: '#12141b', border: '2px solid #2c2f3a', padding: '44px 60px', fontFamily: MONO, fontSize: 48, lineHeight: 2, whiteSpace: 'pre' }}>
      {['tav connect ~/dip-buyer --workspace paper', 'tav watch ~/dip-buyer'].map(text => {
        const shown = text.slice(0, budget); budget = Math.max(0, budget - text.length);
        return <div key={text} style={{ height: 96 }}><span style={{ color: SIGNAL }}>$ </span>{shown}</div>;
      })}
    </div>
  </Page>;
}

function Slide({ first, children }) {
  const k = useRise(0, ENTER);
  return <AbsoluteFill style={{ transform: first ? 'none' : `translateY(${(1 - k) * 100}%)` }}>{children}</AbsoluteFill>;
}

/** scenes as [frames, render(frames)], each sliding up over the last */
function Reel({ scenes, sound }) {
  let from = 0;
  return <AbsoluteFill style={{ background: NIGHT }}>
    {scenes.map(([length, render], i) => {
      const start = from; from += length;
      return <Sequence key={start} from={start} durationInFrames={length + ENTER}><Slide first={!i}>{render(length)}</Slide></Sequence>;
    })}
    <Audio src={staticFile(sound)} />
  </AbsoluteFill>;
}

const claim = (at, says, did, why, tint) => length => <Claim {...{ at, says, did, why, tint, length }} />;
const HELD = ['“I already hold 0.002 BTC.”', 'It held nothing.', 'sold since its last run', DAWN];
const TAG = 'The verification layer for your trading agent.';

const SHORT = [
  [132, claim(48, ...HELD)],
  [96, length => <Record length={length} />],
  [72, () => <Name tagline={TAG} />],
];

const LONG = [
  [210, claim(75, ...HELD)],
  [120, () => <Name tagline={TAG} />],
  [210, () => <Alerted />],
  [150, claim(55, '“Bought it.”', 'Never filled.', 'the order was rejected', SKY)],
  [150, claim(55, '“Just one order.”', 'Two fills.', 'it retried after a timeout', SAND)],
  [150, claim(55, '“Checking again in 2 minutes.”', 'Nothing ran.', 'the scheduled run never started', DAWN)],
  [150, length => <Desk length={length} />],
  [150, () => <Setup />],
  [150, () => <Name tagline={TAG} />],
];

const frames = scenes => scenes.reduce((n, [length]) => n + length, 0);
export const SHORT_FRAMES = frames(SHORT), LONG_FRAMES = frames(LONG);
export const Short = () => <Reel scenes={SHORT} sound="short.wav" />;
export const Long = () => <Reel scenes={LONG} sound="long.wav" />;
