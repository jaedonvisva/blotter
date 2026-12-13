import { Composition, registerRoot } from 'remotion';
import { BEAT, BEATS, Blotter, FPS } from './blotter/Blotter.jsx';
import { LONG_FRAMES, Long, SHORT_FRAMES, Short } from './blotter/Pitch.jsx';

const size = { width: 1920, height: 1080, fps: FPS };
registerRoot(() => <>
  <Composition id="Blotter" component={Blotter} {...size} durationInFrames={BEATS * BEAT} />
  <Composition id="Short" component={Short} {...size} durationInFrames={SHORT_FRAMES} />
  <Composition id="Long" component={Long} {...size} durationInFrames={LONG_FRAMES} />
</>);
