# Blotter spot

A 47 second video built with [Remotion](https://remotion.dev) (free for individuals and teams of up to three; check
their licence otherwise). The footage is not in git: record it first, which needs Kraken paper, Chrome and Ollama.

```sh
npm install
npm run capture     # records the agents into ../data/video/footage
npm run render      # writes ../data/video/blotter.mp4
```

The times and sizes in `src/blotter/Blotter.jsx` are copied from one recorded run: update them after capturing a new one.
Fonts (Futura, Avenir Next, Menlo) are the ones that ship with macOS.
