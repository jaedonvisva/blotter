"""Sound for the pitch: a soft note as each scene arrives, a rising sweep for the line, a low hit for the truth."""
import math, random, struct, sys, wave

RATE, FPS = 44100, 30
# name: (frames where scenes begin, total frames, frames where the line starts to cross)
LAYOUTS = {"short": ([0, 132, 228], 300, [48]),
           "long": ([0, 210, 330, 540, 690, 840, 990, 1140, 1290], 1440, [75, 595, 745, 895])}


def main(out: str, layout: str) -> None:
    scenes, length, wipes = LAYOUTS[layout]
    total = int(length / FPS * RATE)
    mix = [0.0] * total
    rnd = random.Random(3)

    def add(frame, seconds, fn):
        start = int(frame / FPS * RATE)
        for i in range(int(seconds * RATE)):
            if start + i < total:
                mix[start + i] += fn(i / RATE)

    def bell(f, gain=.2):
        return lambda t: gain * (math.sin(2 * math.pi * f * t) + .3 * math.sin(6 * math.pi * f * t) * math.exp(-8 * t)) * math.exp(-4 * t) * min(1, t * 300)

    def pad(f, seconds):
        return lambda t: .03 * math.sin(2 * math.pi * f * t) * math.sin(math.pi * t / seconds)

    def sweep(seconds):
        low = [0.0]
        def fn(t):
            k = t / seconds
            low[0] += (.02 + .4 * k * k) * (rnd.uniform(-1, 1) - low[0])  # noise through a filter that opens
            return .55 * low[0] * math.sin(math.pi * min(1, k)) ** 1.5
        return fn

    def hit(t):
        return .9 * math.sin(2 * math.pi * (48 * t + 3 * (1 - math.exp(-25 * t)))) * math.exp(-6 * t)

    for n, bar in enumerate(range(0, length - 60, 60)):  # a quiet bed, one chord every two seconds
        root = (130.81, 110.0, 87.31, 98.0)[n % 4]
        for f in (root, root * 1.5, root * 2):
            add(bar, 2.0, pad(f, 2.0))
    for i, frame in enumerate(scenes):
        add(frame + 6, 1.0, bell((523.25, 587.33, 659.25, 783.99)[i % 4]))
    for frame in wipes:
        add(frame, .9, sweep(.9))
        add(frame + 25, .9, hit)
    end = scenes[-1]
    add(end + 16, .9, hit)
    for f in (261.63, 392.0, 523.25, 659.25):
        add(end + 16, 3.5, lambda t, f=f: .1 * math.sin(2 * math.pi * f * t) * math.exp(-1.0 * t) * min(1, t * 40))

    peak = max(map(abs, mix))
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", "none"))
        w.writeframes(b"".join(struct.pack("<h", int(v / peak * .75 * min(1, (total - i) / RATE * 2) * 32767)) for i, v in enumerate(mix)))


if __name__ == "__main__":
    main(*sys.argv[1:])
