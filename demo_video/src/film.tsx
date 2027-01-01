import React from "react";
import { AbsoluteFill, Audio, Img, staticFile, useCurrentFrame } from "remotion";
import { camera, Key, travel } from "./camera";
import { Icon, Mark } from "./icons";
import { Desktop } from "./desktop";
import { thread } from "./layout";
import { Phone, Tap } from "./phone";
import places from "./places.json";
import { App, Chat, FEED, RAISE, Start, Store, Typed } from "./screens";
import { ASK, BRAND, brandAt, SEND, TYPE, typedAt } from "./typing";
import { beatAt, BEAT, clamp, FPS, mix, ramp, settle } from "./time";

const PAPER = "#FAFAF8", INK = "#0E1512";
const FACE = '-apple-system, BlinkMacSystemFont, "SF Pro Display", sans-serif';
const SENT = 7.75, DROP = 36, SHOP = 40, SPIN = 44.5, THREE = 57, DESK = 60, MADE = 65, END = 70;

const keys: Key[] = [
  { b: SENT, cut: true, fx: 196, fy: 426, z: 1.02, x: 960, y: 560, rx: 6, ry: -14, rz: 0 },
  { b: SENT + 0.01, z: 3.05, fx: 205, fy: 236, x: 960, y: 540, rx: 0, ry: 0, speed: 4.6, push: 0.006 },
  { b: 11.3, fy: 352, fx: 196, z: 2.95, push: 0.006 },
  { b: 13, fy: 470 }, { b: 14.5, fy: 545 }, { b: 15.5, fy: 620 },
  { b: 16.7, z: 1.42, fy: 500, x: 1345, ry: -15, rx: 4, speed: 4.4, push: 0.012 },
  { b: 23, z: 2.12, fy: 330, x: 1375, ry: -5, rx: 1, speed: 4.6 },
  { b: 25.6, fy: 372, speed: 3.4 },
  { b: 28.6, fy: 520, speed: 4.4 },
  { b: 30.4, z: 2.2, fy: 600, speed: 4.6 },
  { b: 32.2, z: 1.5, fy: 540, x: 1345, ry: 13, rx: 4, speed: 4.6, push: 0.012 },
  { b: SHOP, cut: true, z: 4.95, fx: 196.4, fy: 357, x: 960, y: 540, rx: 0, ry: 0 },
  { b: SHOP + 0.12, z: 1.13, fx: 196, fy: 426, x: 1330, rx: 6, ry: -19, speed: 4.4, push: 0.01 },
  { b: SPIN, ry: 345, z: 1.1, rx: 3, speed: 4.6 },
  { b: 46.2, z: 1.72, fy: 330, x: 1345, ry: 350, speed: 4.2, push: 0.01 },
  { b: FEED + 0.2, z: 2.42, fx: 200, fy: 475, x: 960, ry: 360, rx: 0, speed: 4.8, push: 0.006 },
  { b: 52.3, fy: 590, z: 2.7, speed: 4 },
  { b: 54.7, z: 1.42, fx: 196, fy: 500, x: 1345, ry: 374, rx: 4, speed: 4.4, push: 0.012 },
  { b: THREE - 0.1, z: 0.8, x: 1296, y: 540, fy: 426, rx: 0, ry: 360, speed: 4.8, push: 0.006 },
  { b: DESK, z: 0.88, x: 800, y: 618, ry: 372, rx: 3, speed: 4.4, push: 0.004 },
  { b: MADE, z: 1.16, x: 1330, y: 540, ry: 343, rx: 4, speed: 4.4, push: 0.01 },
  { b: END, z: 0.021, x: 960, y: 500, ry: 360, rx: 0, speed: 6.4 },
];
const look = camera(keys);

const SHIRTS = { night_owl: "#DDD7CB", slow_tide: "#C9D8DD", day_one: "#E5DEC6" } as const;
type Shirt = keyof typeof SHIRTS;

/** The shirts that are about to exist, drifting past behind the message box. */
const Wall = ({ beat }: { beat: number }) => {
  const order: Shirt[] = ["night_owl", "slow_tide", "day_one"], w = 520, h = 580, gap = 26, t = beat * BEAT;
  return <div style={{ position: "absolute", left: "50%", top: "50%", transform: `rotate(-9deg) scale(${1.12 + t * 0.012})` }}>
    {[-2, -1, 0, 1, 2].map((c) => <div key={c} style={{ position: "absolute", left: c * (w + gap) - w / 2, top: 0, transform: `translateY(${(c % 2 ? 1 : -1) * t * 46 + (c % 2 ? -110 : 60)}px)` }}>
      {[-2, -1, 0, 1, 2].map((r) => { const s = order[(((r * 2 + c) % 3) + 3) % 3]; return <div key={r} style={{ position: "absolute", top: r * (h + gap) - h / 2, width: w, height: h, borderRadius: 34, background: SHIRTS[s], display: "flex", alignItems: "center", justifyContent: "center" }}><Img src={staticFile(`${s}.png`)} style={{ width: 400, filter: "drop-shadow(0 18px 22px rgba(40,40,30,.22))" }} /></div>; })}
    </div>)}
  </div>;
};

const typed = (beat: number) => ASK.slice(0, typedAt.filter((x) => x <= beat).length);
const blink = (beat: number, busy: boolean) => (busy || beat % 1.8 < 1 ? 1 : 0);

const Opening = ({ beat }: { beat: number }) => {
  const press = Math.max(0, 1 - Math.abs(beat - SEND) / 0.18), arrive = settle(beat, -0.6, 7), z = 1 + beat * 0.006, text = typed(beat);
  const near = clamp((beat - SEND + 0.7) / 0.45), gone = clamp((beat - SEND - 0.15) / 0.35), e = 1 - (1 - near) ** 3;
  return <AbsoluteFill style={{ background: "#D9D8D0", overflow: "hidden" }}>
    <div style={{ position: "absolute", inset: 0, filter: "blur(5px)" }}><Wall beat={beat} /></div>
    <div style={{ position: "absolute", left: 330, top: 640, width: 1260, height: 268, borderRadius: 66, background: "#fff", boxShadow: "0 2px 6px rgba(20,30,24,.08),0 40px 90px -20px rgba(20,30,24,.38)", transform: `translateY(${(1 - arrive) * 60}px) scale(${z})`, willChange: "transform", opacity: arrive, fontFamily: FACE, color: INK }}>
      <div style={{ position: "absolute", left: 56, top: 50, fontSize: 54, letterSpacing: "-0.022em", lineHeight: "66px" }}>{text ? <Typed text={text} caret={blink(beat, beat > TYPE[0] && beat < TYPE[1])} size={2} /> : <span style={{ color: "#A2ABA6" }}>Ask anything</span>}</div>
      <div style={{ position: "absolute", left: 50, bottom: 40, display: "flex", gap: 36, color: "#38423D", alignItems: "center", height: 84 }}><Icon name="plus" size={56} width={1.6} /></div>
      <div style={{ position: "absolute", right: 40, bottom: 38, display: "flex", gap: 36, alignItems: "center", color: "#38423D" }}><Icon name="mic" size={50} width={1.6} /><span style={{ width: 92, height: 92, borderRadius: 46, background: text ? INK : "#C9CDC9", color: "#fff", display: "flex", alignItems: "center", justifyContent: "center", transform: `scale(${1 - press * 0.09})` }}><Icon name="up" size={46} width={2} /></span></div>
  {beat > 0.95 && beat < 2.6 && <div style={{ position: "absolute", left: 40, bottom: 288, width: 560, borderRadius: 44, background: "#fff", padding: 18, boxShadow: "0 2px 6px rgba(20,30,24,.08),0 30px 70px -18px rgba(20,30,24,.4)", opacity: Math.min(settle(beat, 0.95, 16), 1 - settle(beat, 2.15, 16)), transform: `translateY(${(1 - settle(beat, 0.95, 16)) * 24}px)` }}>
        <div style={{ display: "flex", alignItems: "center", gap: 24, padding: 16, borderRadius: 30, background: "#F3F4F1" }}><span className="scr" style={{ background: "none", minHeight: 0, minWidth: 0 }}><Mark size={76} /></span><span><b style={{ display: "block", fontSize: 38, fontWeight: 650, letterSpacing: "-0.02em", lineHeight: 1.15 }}>Gluons</b><span style={{ fontSize: 28, color: "#5B6660", letterSpacing: "-0.01em" }}>Build and run a business</span></span></div></div>}
      {near > 0 && gone < 1 && <div style={{ position: "absolute", right: 86 - 52, bottom: 84 - 52 - (1 - e) * 90, width: 104, height: 104, borderRadius: 52, opacity: e * (1 - gone), transform: `scale(${1.25 - 0.25 * e - 0.15 * press + 0.3 * gone})`, background: `rgba(120,130,124,${0.4 + 0.2 * press})`, border: "3.5px solid rgba(255,255,255,.92)", boxShadow: "0 8px 30px rgba(10,20,14,.3)" }} />}
    </div>
  </AbsoluteFill>;
};

/** One shirt, two, three, then back to the first, which is already the top of the store. */
const Drop = ({ beat }: { beat: number }) => {
  const two = settle(beat, DROP + 1, 11), three = settle(beat, DROP + 2, 11), back = settle(beat, DROP + 3.15, 11);
  const first = mix(mix(1920, 960, two), 640, three), one = mix(first, 1920, back), rest = [first, mix(1920, 1280, three)];
  const big = places.store[".s-hero img"][2] * 4.95, small = 640;
  const size = mix(mix(mix(big, 900, two), small, three), big, back), push = 1 + (beat - DROP) * 0.012 * (1 - back);
  const panel = (s: Shirt, left: number, width: number, shirt: number, at: number) => { const p = settle(beat, at, 8); return <div key={s} style={{ position: "absolute", top: 0, bottom: 0, left, width: width + 1, background: SHIRTS[s], overflow: "hidden" }}><Img src={staticFile(`${s}.png`)} style={{ position: "absolute", left: "50%", top: "50%", width: shirt, transform: `translate(-50%,-50%) scale(${mix(1.12, 1, p) * push})`, filter: `drop-shadow(0 ${shirt * 0.045}px ${shirt * 0.055}px rgba(40,40,30,.2))` }} /></div>; };
  const off = back * 1400;
  return <AbsoluteFill style={{ background: SHIRTS.night_owl }}>{panel("night_owl", 0, one, size, DROP - 0.3)}
    {two > 0 && panel("slow_tide", mix(1920, rest[0], two) + off, mix(960, 640, three), mix(900, small, three), DROP + 1)}
    {three > 0 && panel("day_one", rest[1] + off, 640, small, DROP + 2)}
  </AbsoluteFill>;
};

const appTaps: Tap[] = [{ b: FEED - 0.05, x: 196, y: 800 }, { b: RAISE, x: 88 + 65, y: 678 }];

const Screen = ({ beat, turn }: { beat: number; turn: number }) => {
  if (beat < DROP) return <Chat beat={beat} />;
  if (turn < 90 && beat < SPIN + 3) return <Store beat={beat} scroll={settle(beat, 42, 4.2) * 440} />;
  const open = settle(beat, MADE + 0.1, 10);
  return <>
    <App beat={beat} taps={appTaps} />
    {open > 0 && <div style={{ position: "absolute", inset: 0, zIndex: 45, borderRadius: 55, overflow: "hidden", background: "#fff", opacity: clamp(open * 4), transform: `scale(${mix(0.35, 1, open)})` }}><Start text={BRAND.slice(0, brandAt.filter((x) => x <= beat).length)} caret={blink(beat, beat < 69.2)} /></div>}
    {beat > END && <div style={{ position: "absolute", inset: 0, zIndex: 80, background: "#1D7A50", opacity: ramp(beat, END + 0.15, END + 0.55) }} />}
  </>;
};

const World = ({ beat }: { beat: number }) => {
  if (beat < SENT) return <Opening beat={beat} />;
  if (beat >= DROP && beat < SHOP) return <Drop beat={beat} />;
  const pose = look(beat), gone = beat > END ? clamp((0.06 - pose.z) / 0.03) : 0;
  if (beat > END + 1.8) return null;
  return <>
    <Desktop into={settle(beat, DESK, 5)} late={settle(beat, DESK + 0.6, 5)} out={settle(beat, MADE - 0.1, 5.5)} />
    {([[-1, 0], [1, 2]] as const).map(([side, page]) => { const p = settle(beat, THREE + 0.15, 5) * (1 - settle(beat, DESK - 0.25, 7)); return p < 0.01 ? null : <Phone key={page} pose={{ ...pose, x: pose.x + side * 386 * p, z: pose.z * mix(0.9, 0.97, p), ry: pose.ry }} ground="#F5F6F3" shadow={p}><App beat={beat} taps={[]} only={page} /></Phone>; })}
    <div style={{ opacity: 1 - gone }}><Phone pose={pose} shadow={1 - clamp((0.6 - pose.z) * 3)} ink={beat >= SHOP && pose.ry < 90 ? "#fff" : INK} ground={beat >= SPIN && pose.ry > 90 ? "#F5F6F3" : "#fff"}><Screen beat={beat} turn={pose.ry} /></Phone></div>
  </>;
};

/** Large words that arrive grey and turn black as they are said. */
const Caption = ({ beat, from, to, lines, top, step = 0.2, left = 128, at }: { beat: number; from: number; to: number; lines: string[]; top?: number; step?: number; left?: number; at?: number[] }) => {
  if (beat < from || beat > to + 0.6) return null;
  const out = clamp((beat - to) / 0.5); let i = 0;
  return <div style={{ position: "absolute", left, top: top ?? 540 - lines.length * 51, fontFamily: FACE, fontWeight: 700, fontSize: 94, lineHeight: "102px", letterSpacing: "-0.037em", opacity: 1 - out }}>
    {lines.map((line, l) => <div key={l} style={{ whiteSpace: "pre" }}>{line.split(" ").map((w) => { const start = at ? at[i] ?? at[at.length - 1] : from + i * step; i++; const p = settle(beat, start, 14), dark = clamp((beat - start - 0.12) / 0.55); return <span key={i} style={{ display: "inline-block", whiteSpace: "pre", opacity: clamp(p * 1.4), transform: `translateY(${(1 - p) * 14}px)`, color: `rgb(${mix(186, 14, dark)},${mix(193, 21, dark)},${mix(189, 18, dark)})` }}>{w + " "}</span>; })}</div>)}
  </div>;
};

const Ending = ({ beat }: { beat: number }) => {
  if (beat < END + 0.3) return null;
  const pose = look(beat), dot = clamp((0.075 - pose.z) / 0.03), grow = settle(beat, END + 1.9, 11), part = settle(beat, END + 2.5, 8), url = settle(beat, END + 3.6, 9), fine = settle(beat, END + 4.4, 9);
  const size = mix(26 * dot, 148, grow), x = mix(pose.x, 960, grow) + part * -262, edge = x + size / 2;
  return <AbsoluteFill style={{ fontFamily: FACE }}>
    <div style={{ position: "absolute", left: edge, top: 400, width: 700, height: 200, overflow: "hidden" }}><div style={{ position: "absolute", left: 30, top: 0, height: 200, display: "flex", alignItems: "center", fontSize: 150, fontWeight: 700, letterSpacing: "-0.045em", color: `rgb(${mix(200, 14, part)},${mix(206, 21, part)},${mix(202, 18, part)})`, opacity: clamp(part * 1.6 - 0.1), transform: `translateX(${(1 - part) * -300}px)` }}>Gluons</div></div>
    <div style={{ position: "absolute", left: x - size / 2, top: mix(pose.y, 500, grow) - size / 2, width: size, height: size, borderRadius: mix(50, 28, grow) + "%", overflow: "hidden", background: `rgb(${mix(29, 15, grow)},${mix(122, 42, grow)},${mix(80, 31, grow)})` }}>
      <div className="scr" style={{ position: "absolute", inset: 0, background: "none", opacity: clamp(grow * 2 - 0.9) }}><Mark size={size} /></div></div>
    <div style={{ position: "absolute", left: 0, right: 0, top: 640, textAlign: "center", fontSize: 36, letterSpacing: "-0.012em", color: "#3E4843", opacity: url, transform: `translateY(${(1 - url) * 12}px)` }}>github.com/kowstav/gluons_app</div>
    <div style={{ position: "absolute", left: 0, right: 0, bottom: 64, textAlign: "center", fontSize: 24, color: "#6B7670", opacity: fine }}>Shown with demo data and simulated connections, in a demo assistant. Shortened for length.</div>
  </AbsoluteFill>;
};

export const Film = ({ music = true, blur = true }: { music?: boolean; blur?: boolean }) => {
  const frame = useCurrentFrame(), beat = beatAt(frame), one = 1 / FPS / BEAT;
  // A shutter that is open for half of each frame. The faster the picture moves, the more moments are drawn into it.
  const far = beat >= SENT && !(beat >= DROP && beat < SHOP) ? travel(look(beat), look(beat - one / 2)) + (beat < DROP ? Math.abs(thread(beat).scroll - thread(beat - one / 2).scroll) * look(beat).z : beat > 41 && beat < SPIN ? Math.abs(settle(beat, 42, 4.2) - settle(beat - one / 2, 42, 4.2)) * 440 : 0) : beat >= DROP && beat < SHOP ? Math.abs(settle(beat, DROP + 1, 11) - settle(beat - one / 2, DROP + 1, 11)) * 960 + Math.abs(settle(beat, DROP + 2, 11) - settle(beat - one / 2, DROP + 2, 11)) * 640 + Math.abs(settle(beat, DROP + 3.15, 11) - settle(beat - one / 2, DROP + 3.15, 11)) * 1400 : 0;
  const same = (b: number) => [SENT, DROP, SHOP].every((cut) => (b < cut) === (beat < cut));
  const n = blur ? Math.min(9, Math.max(1, Math.ceil(far / 4))) : 1, moments = Array.from({ length: n }, (_, i) => beat - (i / n) * (one / 2)).filter((b, i) => i === 0 || same(b));
  return <AbsoluteFill style={{ background: PAPER, WebkitFontSmoothing: "antialiased" }}>
    {beat > SENT && !(beat >= DROP && beat < SHOP) && <>
      <Caption beat={beat} from={17.3} to={22.6} lines={["First, it gets", "to know you."]} />
      <Caption beat={beat} from={23.7} to={29.6} lines={["You make", "the calls.", "Gluons does", "the rest."]} at={[23.7, 23.9, 24.1, 24.3, 25.8, 26, 26.2, 26.4]} />
      <Caption beat={beat} from={32.8} to={35.8} lines={["Connect", "once."]} />
      <Caption beat={beat} from={41} to={44.4} lines={["A store, ready", "for your review."]} />
      <Caption beat={beat} from={46.3} to={49.6} lines={["Watch it", "run."]} />
      <Caption beat={beat} from={54.9} to={56.9} lines={["It asks before", "it acts."]} step={0.15} />
      <Caption beat={beat} from={57.5} to={59.7} lines={["Three pages.", "That’s it."]} />
      <Caption beat={beat} from={60.6} to={64.6} lines={["On iPhone,", "Mac and", "the web."]} top={250} left={110} />
      <Caption beat={beat} from={65.4} to={69.7} lines={["Made for", "ChatGPT,", "Claude", "and Gemini."]} at={[65.4, 65.6, 66, 67, 68, 68.2]} />
    </>}
    {moments.map((b, i) => <AbsoluteFill key={i} style={{ opacity: 1 / (i + 1) }}><World beat={b} /></AbsoluteFill>)}
    <Ending beat={beat} />
    {music && <Audio src={staticFile("score.wav")} />}
  </AbsoluteFill>;
};
