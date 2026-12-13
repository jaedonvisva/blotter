import { Composition, registerRoot } from 'remotion';
import { BEAT, BEATS, Blotter, FPS } from './blotter/Blotter.jsx';

registerRoot(() => <Composition id="Blotter" component={Blotter} width={1920} height={1080} fps={FPS} durationInFrames={BEATS * BEAT} />);
