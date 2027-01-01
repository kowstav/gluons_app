# The Gluons film

44 seconds, 1920 × 1080 or 3840 × 2160, 60 frames a second. It is drawn with [Remotion](https://www.remotion.dev) from the
product's own screens: `src/pages.json` holds the real pages' markup, and `src/site.css` is the website's stylesheet.

Not everything is a recording. The assistant around the cards is a labelled demo assistant, three of the setup questions are
left out for time, and the Mac window is a real picture of the app with its sidebar redrawn. The closing card says it uses
demo data and simulated connections.

```bash
npm ci
npm run preview        # opens the film in a browser to scrub through
npm run check          # types
npm run film           # renders out/film.mp4, needs ffmpeg and Google Chrome
```

`npm run film` uses Apple's system font, so render it on a Mac. Set `SCALE=2` for 4K and `BLUR=0` for a quick look without
motion blur. It renders six parts side by side with one browser tab each. Several tabs in one browser sometimes capture a
half-drawn frame. At 4K, Chrome also drops parts of a frame now and then, even with the graphics memory that
`tools/chrome.sh` allows it. Check every render and redraw what broke. Every frame draws the same way each time:

```bash
python3 tools/jumps.py ffmpeg out/film.mp4                    # two jumps in a row mean a broken frame, single ones are cuts
node tools/frames.mjs out/site out/redo 2 636 656             # draws those frames again, at the film's own SCALE
python3 tools/splice.py ffmpeg out/film.mp4 out/redo gluons-demo-4k.mp4 gluons-demo.mp4
```

## Change something

| What | Where |
| --- | --- |
| Words on the left, camera moves, the order of the shots | `src/film.tsx` |
| The conversation and its timing, in beats at 110 a minute | `src/messages.tsx` |
| The pages on the phone | Start `scripts/demo.py`, then `npm run capture`, `npm run pages`, `npm run measure` |
| The music | `tools/score.py`. It is made from the film's own events, so it stays in time. `npm run sound` needs Python with numpy and scipy |
