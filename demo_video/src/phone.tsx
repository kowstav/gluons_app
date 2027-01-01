import React from "react";
import { Pose } from "./camera";

export const W = 393, H = 852;
const EDGE = 12, RADIUS = 55, DEPTH = 44;

const Status = ({ ink }: { ink: string }) => (
  <div style={{ position: "absolute", inset: "0 0 auto", height: 54, color: ink, zIndex: 60, fontFamily: "-apple-system, BlinkMacSystemFont, sans-serif" }}>
    <span style={{ position: "absolute", left: 50, top: 18, fontSize: 17, fontWeight: 600, letterSpacing: -0.3, lineHeight: "22px" }}>9:41</span>
    <span style={{ position: "absolute", left: 133.5, top: 11, width: 126, height: 37, borderRadius: 20, background: "#000" }} />
    <svg style={{ position: "absolute", right: 31, top: 22 }} width="79" height="14" viewBox="0 0 79 14" fill="currentColor">
      <rect x="0" y="8.5" width="3.2" height="4.5" rx="1" /><rect x="5" y="6" width="3.2" height="7" rx="1" /><rect x="10" y="3.3" width="3.2" height="9.7" rx="1" /><rect x="15" y=".5" width="3.2" height="12.5" rx="1" />
      <path d="M33.5 2.7c2.4 0 4.6.9 6.2 2.5l1.3-1.3A10.6 10.6 0 0 0 33.5.9c-2.9 0-5.6 1.1-7.5 3l1.3 1.3a8.8 8.8 0 0 1 6.2-2.5Zm0 4c1.3 0 2.5.5 3.4 1.3l1.3-1.3a6.7 6.7 0 0 0-9.4 0L30.1 8c.9-.8 2.1-1.3 3.4-1.3Zm0 3.7c-.8 0-1.4.3-1.9.8l1.9 1.9 1.9-1.9c-.5-.5-1.1-.8-1.9-.8Z" />
      <rect x="50.5" y=".9" width="23" height="11.8" rx="3.6" fill="none" stroke="currentColor" strokeOpacity=".38" /><rect x="52" y="2.4" width="20" height="8.8" rx="2.3" /><path d="M75 4.7v4.2c.8-.4 1.4-1.2 1.4-2.1S75.8 5.1 75 4.7Z" opacity=".45" />
    </svg>
  </div>
);

const Side = () => <>{Array.from({ length: DEPTH / 2 - 1 }, (_, i) => i + 1).map((i) => {
  const edge = i < 2 || i > DEPTH / 2 - 3;
  return <div key={i} style={{ position: "absolute", inset: -EDGE, borderRadius: RADIUS + EDGE, transform: `translateZ(${-i * 2}px)`, background: edge ? "#6F746F" : "linear-gradient(180deg,#B9BDB8,#9CA19C 12%,#8C918C 50%,#A4A8A3 88%,#BFC3BE)" }} />;
})}</>;

const Lens = ({ x, y }: { x: number; y: number }) => <div style={{ position: "absolute", left: x, top: y, width: 82, height: 82, borderRadius: 41, background: "radial-gradient(circle at 50% 50%,#0a0c0b 0 34%,#1b2320 36% 52%,#0b0e0d 54% 74%,#5b615c 76% 82%,#2a2f2c 84%)" }} />;
const Back = () => (
  <div style={{ position: "absolute", inset: -EDGE, borderRadius: RADIUS + EDGE, transform: `translateZ(${-DEPTH}px) rotateY(180deg)`, backfaceVisibility: "hidden", background: "linear-gradient(115deg,#26332c,#1b2620 45%,#223029)", boxShadow: "inset 0 0 0 2px #7c827d" }}>
    <div style={{ position: "absolute", left: 18, top: 18, width: 192, height: 192, borderRadius: 50, background: "#202c26", boxShadow: "inset 0 0 0 1.5px #3c4943,0 6px 18px rgba(0,0,0,.35)" }}><Lens x={12} y={12} /><Lens x={12} y={98} /><Lens x={98} y={55} /></div>
  </div>
);

/** The phone, held at a pose. The screen inside is live markup, so it stays sharp however close the camera comes. */
export const Phone = ({ pose, children, ink = "#0E1512", ground = "#fff", shadow = 1 }: { pose: Pose; children: React.ReactNode; ink?: string; ground?: string; shadow?: number }) => {
  const turned = Math.abs(((pose.ry + 180) % 360 + 360) % 360 - 180) > 0.4 || Math.abs(pose.rx) > 0.4, near = pose.z > 2.2;
  // A tilted layer is drawn once and then stretched, so it is laid out at about the size the camera sees it.
  const fine = pose.z < 0.95 ? 1 : pose.z < 1.3 ? 1.5 : pose.z < 1.62 ? 2 : 3;
  return (
    <div style={{ position: "absolute", inset: 0, perspective: 2800, perspectiveOrigin: `${pose.x}px ${pose.y}px`, overflow: "hidden" }}>
      <div style={{ position: "absolute", left: 0, top: 0, width: W, height: H, transformStyle: "preserve-3d", transformOrigin: "0 0", transform: `translate3d(${pose.x}px,${pose.y}px,0) scale3d(${pose.z},${pose.z},${pose.z}) rotateX(${pose.rx}deg) rotateY(${pose.ry}deg) rotateZ(${pose.rz}deg) translate3d(${-pose.fx}px,${-pose.fy}px,0)` }}>
        {!near && shadow > 0 && <div style={{ position: "absolute", inset: "30px 6px -34px", borderRadius: 80, transform: `translateZ(${-DEPTH - 6}px)`, background: "rgba(24,36,30,.34)", filter: "blur(38px)", opacity: shadow }} />}
        {turned && !near && <><Side /><Back /></>}
        <div style={{ position: "absolute", left: -EDGE, top: -EDGE, width: (W + 2 * EDGE) * fine, height: (H + 2 * EDGE) * fine, transform: `scale(${1 / fine})`, transformOrigin: "0 0", backfaceVisibility: "hidden" }}>
          <div style={{ zoom: fine, position: "relative", width: W + 2 * EDGE, height: H + 2 * EDGE, borderRadius: RADIUS + EDGE, background: "linear-gradient(140deg,#D3D6D1,#9A9F9A 30%,#7F8580 60%,#C2C6C1)", boxShadow: near ? "0 10px 40px rgba(24,36,30,.18)" : undefined }}>
          <div style={{ position: "absolute", inset: 3, borderRadius: RADIUS + EDGE - 3, background: "#050706" }} />
          <div className="scr" style={{ position: "absolute", left: EDGE, top: EDGE, width: W, height: H, borderRadius: RADIUS, overflow: "hidden", background: ground, minHeight: 0, minWidth: 0 }}>
            {children}
            <Status ink={ink} />
            <div style={{ position: "absolute", left: 128, bottom: 8, width: 137, height: 5, borderRadius: 3, background: ink, zIndex: 60 }} />
          </div>
          </div>
        </div>
      </div>
    </div>
  );
};

/** A finger on the glass. It arrives, presses, and lifts. */
export type Tap = { b: number; x: number; y: number };
export const Taps = ({ taps, beat }: { taps: Tap[]; beat: number }) => <>{taps.map((t) => {
  const from = t.b - 0.55, near = Math.min(1, Math.max(0, (beat - from) / 0.4)), gone = Math.min(1, Math.max(0, (beat - t.b - 0.12) / 0.35)), down = Math.max(0, 1 - Math.abs(beat - t.b) / 0.16);
  if (near <= 0 || gone >= 1) return null;
  const e = 1 - (1 - near) ** 3;
  return <div key={t.b} style={{ position: "absolute", left: t.x - 21, top: t.y - 21 + (1 - e) * 26, width: 42, height: 42, borderRadius: 21, zIndex: 70, opacity: e * (1 - gone), transform: `scale(${1.25 - 0.25 * e - 0.16 * down + 0.3 * gone})`, background: `rgba(120,130,124,${0.38 + 0.2 * down})`, border: "1.5px solid rgba(255,255,255,.9)", boxShadow: "0 3px 12px rgba(10,20,14,.28)" }} />;
})}</>;
