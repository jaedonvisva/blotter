# Blotter videos

Built with [Remotion](https://remotion.dev) (free for individuals and teams of up to three; check their licence
otherwise). Footage and renders are not in git, so record the footage first.

```sh
npm install
npm run capture          # fleet footage: Kraken paper, Chrome, Ollama
npm run capture:watch    # one real watched run: Kraken paper, Chrome, your Claude plan
npm run render:short     # 10s, writes ../data/video/short.mp4
npm run render:long      # 48s, writes ../data/video/long.mp4
npm run render           # the older 47s spot, writes ../data/video/blotter.mp4
```

The pitch cuts are in `src/blotter/Pitch.jsx`. Some of their lines and screen regions were chosen for one recorded run:
check them after capturing a new one. Fonts are the ones that ship with macOS.
