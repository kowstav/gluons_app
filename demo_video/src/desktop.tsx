import React from "react";
import { Img, staticFile } from "remotion";
import { mix } from "./time";

const W = 1240, H = 780, SIDE = 236;
const FACE = "-apple-system, BlinkMacSystemFont, sans-serif";
const Lights = ({ x, y }: { x: number; y: number }) => <>{["#FF5F57", "#FEBC2E", "#28C840"].map((c, i) => <span key={c} style={{ position: "absolute", left: x + i * 23, top: y, width: 14, height: 14, borderRadius: 7, background: c, boxShadow: "inset 0 0 0 .5px rgba(0,0,0,.14)" }} />)}</>;
const glyph = { Live: "M2 12h4l3-8 5 16 3-8h5", Feed: "M4 4h16v16H4zM8 9h8M8 13h8", You: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM5 20a7 7 0 0 1 14 0" };

/** The website, in a plain browser window. The page is a picture of the real site. */
const Web = () => <div style={{ width: W, height: H + 50, borderRadius: 16, overflow: "hidden", background: "#EDEFEC", position: "relative", boxShadow: "0 0 0 1px rgba(20,30,24,.1),0 50px 100px -30px rgba(20,30,24,.35)" }}>
  <Lights x={20} y={18} /><div style={{ position: "absolute", left: W / 2 - 190, top: 10, width: 380, height: 30, borderRadius: 10, background: "#fff", fontFamily: FACE, fontSize: 14.5, color: "#4A554F", display: "flex", alignItems: "center", justifyContent: "center" }}>Gluons</div>
  <Img src={staticFile("web-you.png")} style={{ position: "absolute", left: 0, top: 50, width: W }} />
</div>;

/** The Mac app. Its page is a picture of the real app; the sidebar is redrawn, because the app's own picture leaves it blank. */
const Mac = () => <div style={{ width: W, height: H, borderRadius: 20, overflow: "hidden", background: "#F4F4F1", position: "relative", boxShadow: "0 0 0 1px rgba(20,30,24,.12),0 60px 120px -30px rgba(20,30,24,.42)", fontFamily: FACE }}>
  <div style={{ position: "absolute", left: SIDE, top: 0, width: W - SIDE, height: H, overflow: "hidden" }}><Img src={staticFile("mac-live.png")} style={{ position: "absolute", left: -SIDE, top: 0, width: W }} /></div>
  <div style={{ position: "absolute", left: 8, top: 8, bottom: 8, width: SIDE - 16, borderRadius: 14, background: "#FBFBFA", boxShadow: "0 0 0 .5px rgba(20,30,24,.12),0 2px 10px rgba(20,30,24,.06)" }} />
  <Lights x={24} y={22} />
  {(["Live", "Feed", "You"] as const).map((n, i) => <div key={n} style={{ position: "absolute", left: 18, top: 56 + i * 36, width: SIDE - 36, height: 34, borderRadius: 9, background: i === 0 ? "#DEDFDC" : "none", display: "flex", alignItems: "center", gap: 10, paddingLeft: 12, fontSize: 15, color: "#141A17", boxSizing: "border-box" }}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d={glyph[n]} /></svg>{n}</div>)}
  <div style={{ position: "absolute", left: 24, top: 176, fontSize: 12.5, fontWeight: 600, color: "#8A938E" }}>More</div>
  <div style={{ position: "absolute", left: 32, bottom: 24, width: SIDE - 64, height: 30, borderRadius: 8, background: "#E4E5E2", fontSize: 14, display: "flex", alignItems: "center", justifyContent: "center", color: "#141A17" }}>Northline Tees</div>
</div>;

export const Desktop = ({ into, late, out }: { into: number; late: number; out: number }) => into <= 0.001 || out >= 0.999 ? null : (
  <div style={{ position: "absolute", inset: 0, perspective: 2800, perspectiveOrigin: "50% 45%", overflow: "hidden" }}>
    <div style={{ position: "absolute", left: 1010, top: 96, transformOrigin: "0 50%", transform: `translateX(${mix(1100, 0, into) + out * 1300}px) rotateY(-9deg) scale(.86)` }}><Web /></div>
    <div style={{ position: "absolute", left: 850, top: 262, transformOrigin: "0 50%", transform: `translate3d(${mix(1300, 0, late) + out * 1400}px,0,40px) rotateY(-9deg) scale(.92)` }}><Mac /></div>
  </div>
);
