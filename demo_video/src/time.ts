/** Everything is timed in beats of the music, so a cut or a tap always lands on one. */
export const FPS = 60, BPM = 110, BEAT = 60 / BPM, BEATS = 80;
export const DURATION = Math.round(BEATS * BEAT * FPS);
export const beatAt = (frame: number) => frame / FPS / BEAT;

/** The one way anything here moves: quick to start, slow to settle, never past its mark. */
export const settle = (beat: number, at: number, speed = 9) => {
  const t = (beat - at) * BEAT * speed;
  return t <= 0 ? 0 : 1 - (1 + t) * Math.exp(-t);
};
export const mix = (a: number, b: number, p: number) => a + (b - a) * p;
export const clamp = (v: number, low = 0, high = 1) => Math.min(high, Math.max(low, v));
/** A straight ramp, for typing and counting. */
export const ramp = (beat: number, from: number, to: number) => clamp((beat - from) / (to - from));
