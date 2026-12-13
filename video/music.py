"""An original 120 BPM backing track for the Blotter spot, synthesised with the standard library."""
import math, random, struct, sys, wave

RATE, BEAT = 44100, 0.5
CUTS = [0, 8, 12, 18, 34, 50, 66, 76, 82]                      # beats where the picture changes
ROOTS = [55.0, 43.65, 65.41, 49.0]                             # A, F, C, G
CHORDS = [(440.0, 523.25, 659.25), (349.23, 440.0, 523.25), (523.25, 659.25, 783.99), (392.0, 493.88, 587.33)]
BEATS = 94


def main(out: str) -> None:
    total = int(BEATS * BEAT * RATE)
    mix = [0.0] * total
    rnd = random.Random(7)

    def add(at: float, dur: float, fn) -> None:
        start = int(at * BEAT * RATE)
        for i in range(int(dur * RATE)):
            if start + i < total:
                mix[start + i] += fn(i / RATE)

    def kick(t):  return .9 * math.sin(2 * math.pi * (45 * t + 110 / 30 * (1 - math.exp(-30 * t)))) * math.exp(-9 * t)
    def clap(t):  return .35 * rnd.uniform(-1, 1) * math.exp(-22 * t)
    def hat(t):   return .12 * rnd.uniform(-1, 1) * math.exp(-60 * t)
    def boom(t):  return .8 * math.sin(2 * math.pi * 40 * t) * math.exp(-3 * t) + .25 * rnd.uniform(-1, 1) * math.exp(-14 * t)
    def pluck(f): return lambda t: .16 * (math.sin(2 * math.pi * f * t) + .5 * math.sin(4 * math.pi * f * t)) * math.exp(-9 * t) * min(1, t * 200)
    def bass(f):  return lambda t: .34 * math.tanh(2.5 * math.sin(2 * math.pi * f * t)) * min(1, t * 100) * max(0, 1 - t / .22)

    for b in range(BEATS):
        chord = (b // 4) % 4
        full = 12 <= b < 82
        if b < 8:                                              # the hook: a ticking clock and one note a beat
            add(b, .1, hat); add(b, .4, pluck(CHORDS[0][b % 3]))
        elif b < 11:                                           # build (beat 11 is left empty before the drop)
            add(b, .3, kick); add(b + .5, .08, hat); add(b + .5, .25, bass(ROOTS[chord] * 2))
            if b % 2: add(b, .2, clap)
        elif full:
            add(b, .3, kick)
            if b % 2: add(b, .2, clap)
            for k in (.25, .5, .75): add(b + k, .08, hat)
            add(b, .22, bass(ROOTS[chord])); add(b + .5, .22, bass(ROOTS[chord] * 2))
            for k, note in enumerate((0, 1, 2, 1)): add(b + k / 4, .3, pluck(CHORDS[chord][note]))
        elif b == 82:                                          # end card: one chord, left to ring
            for f in CHORDS[0]: add(b, 4.5, lambda t, f=f: .14 * math.sin(2 * math.pi * f * t) * math.exp(-.9 * t))
            add(b, .3, kick)
    for c in CUTS:
        add(c, 1.0, boom)
    for at in (12, 82):                                        # the opening bell when the name lands, and at the close
        for k in range(3):
            add(at + k * .5, 1.6, lambda t: .2 * sum(a * math.sin(2 * math.pi * f * t) for f, a in ((1046, 1), (2093, .5), (2890, .35), (4180, .2))) * math.exp(-4 * t))
    for case in (18, 34, 50):                          # a two-note blip as each alert row lands
        for k, f in enumerate((1318.5, 987.8)):
            add(case + 7 + k * .25, .18, lambda t, f=f: .3 * math.copysign(1, math.sin(2 * math.pi * f * t)) * math.exp(-14 * t))

    peak = max(map(abs, mix))
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", "none"))
        w.writeframes(b"".join(struct.pack("<h", int(v / peak * .72 * min(1, (total - i) / RATE) * 32767)) for i, v in enumerate(mix)))


if __name__ == "__main__":
    main(sys.argv[1])
