import { messages } from "./messages";
import sizes from "./sizes.json";
import { mix, settle } from "./time";

export const TOP = 120, GAP = 14, LAST = 732;
type Size = { x: number; w: number; h: number; taps: Record<string, number[]> };
const size = (key: string) => (sizes as unknown as Record<string, Size>)[key];

/** Where every message is at this moment. Each one opens, may fold, and pushes the rest, exactly as the real thread does. */
export const thread = (beat: number) => {
  let y = TOP + 8;
  const rows = messages.filter((m) => beat >= m.at).map((m) => {
    const open = size(m.id).h, folded = m.answered ? settle(beat, m.answered, 11) : 0, height = mix(open, m.answered ? size(m.id + ":closed").h : open, folded);
    const here = settle(beat, m.at, 10) * (m.until ? 1 - settle(beat, m.until, 14) : 1), row = { m, y, height, folded, here };
    y += here * (height + GAP);
    return row;
  });
  return { rows, scroll: Math.max(0, y - GAP - LAST) };
};
/** The middle of a button on the screen, once the thread has come to rest around it. */
export const spot = (id: string, tap: string, beat: number) => {
  const t = thread(beat), row = t.rows.find((r) => r.m.id === id)!, [x, y, w, h] = size(id).taps[tap];
  return { x: x + w / 2, y: row.y - t.scroll + y + h / 2 };
};
export const card = (id: string, beat: number) => { const t = thread(beat), r = t.rows.find((q) => q.m.id === id)!; return { top: r.y - t.scroll, height: r.height }; };
