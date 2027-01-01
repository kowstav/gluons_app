import { BEAT, BEATS } from "./time";

/** Where the phone is held: the point of its screen being looked at, how close, where that point sits in the frame, and how it is turned. */
export type Pose = { fx: number; fy: number; z: number; x: number; y: number; rx: number; ry: number; rz: number };
export type Key = Partial<Pose> & { b: number; cut?: boolean; speed?: number; push?: number };

const NAMES = ["fx", "fy", "z", "x", "y", "rx", "ry", "rz"] as const;
const STEP = 1 / 480;

/** One camera that never stops dead: it follows each new pose the way a hand would, and keeps a slow push while it waits. */
export const camera = (keys: Key[]) => {
  const total = Math.ceil((BEATS * BEAT) / STEP) + 2, out = new Float64Array(total * 8);
  const now = [196, 426, Math.log(1), 960, 540, 0, 0, 0], v = new Array(8).fill(0), target = [...now];
  let i = 0, speed = 6, push = 0, since = 0;
  for (let n = 0; n < total; n++) {
    const b = (n * STEP) / BEAT;
    while (i < keys.length && keys[i].b <= b) {
      const k = keys[i++]; NAMES.forEach((name, j) => { const to = k[name]; if (to !== undefined) target[j] = name === "z" ? Math.log(to) : to; });
      speed = k.speed ?? 6; push = k.push ?? 0; since = b;
      if (k.cut) { target.forEach((t, j) => { now[j] = t; v[j] = 0; }); v[2] = push / BEAT; }
    }
    for (let j = 0; j < 8; j++) {
      const goal = target[j] + (j === 2 ? push * (b - since) : 0), a = speed * speed * (goal - now[j]) - 2 * speed * (v[j] - (j === 2 ? push / BEAT : 0));
      v[j] += a * STEP; now[j] += v[j] * STEP; out[n * 8 + j] = now[j];
    }
  }
  return (beat: number): Pose => {
    const t = Math.min(Math.max((beat * BEAT) / STEP, 0), total - 2), n = Math.floor(t), f = t - n;
    const at = (j: number) => out[n * 8 + j] * (1 - f) + out[(n + 1) * 8 + j] * f;
    return { fx: at(0), fy: at(1), z: Math.exp(at(2)), x: at(3), y: at(4), rx: at(5), ry: at(6), rz: at(7) };
  };
};
/** How far the picture moves in one frame, in pixels, which decides how much motion blur it needs. */
export const travel = (a: Pose, b: Pose) => {
  const corner = (p: Pose, cx: number, cy: number) => { const r = Math.PI / 180, w = (cx - p.fx) * p.z, h = (cy - p.fy) * p.z; return [p.x + w * Math.cos(p.ry * r), p.y + h * Math.cos(p.rx * r) + w * Math.sin(p.rz * r)]; };
  return Math.max(...[[0, 0], [393, 0], [0, 852], [393, 852], [196, 426]].map(([x, y]) => { const m = corner(a, x, y), n = corner(b, x, y); const seen = (q: number[]) => q[0] > -200 && q[0] < 2120 && q[1] > -200 && q[1] < 1280; return seen(m) || seen(n) ? Math.hypot(m[0] - n[0], m[1] - n[1]) : 0; }), Math.hypot(a.x - b.x, a.y - b.y));
};
