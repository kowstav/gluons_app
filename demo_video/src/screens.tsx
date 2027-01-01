import React from "react";
import { Icon } from "./icons";
import { spot, thread } from "./layout";
import { AGREE } from "./messages";
import { draw, parse } from "./page";
import pages from "./pages.json";
import { H, Tap, Taps, W } from "./phone";
import places from "./places.json";
import { clamp, mix, ramp, settle } from "./time";

const html = Object.fromEntries(Object.entries(pages).map(([k, v]) => [k, parse(v)])) as Record<keyof typeof pages, ReturnType<typeof parse>>;

const Top = ({ children = "New chat" }: { children?: string }) => (
  <header className="c-top" style={{ position: "absolute", inset: "0 0 auto", background: "rgba(255,255,255,.96)", backdropFilter: "none" }}><a className="c-top-icon"><Icon name="back" size={22} /></a><strong>{children}</strong><span className="c-demo-label">Demo assistant</span></header>
);
const Composer = ({ text = "", caret = 0 }: { text?: string; caret?: number }) => (
  <div className="c-composer" style={{ position: "absolute", left: 0, transform: "none" }}>
    <div style={{ flex: 1, borderRadius: 999, border: "1px solid var(--g-line)", padding: "0 18px", height: 50, fontSize: 16, boxShadow: "0 2px 10px rgba(14,21,18,.05)", background: "#fff", display: "flex", alignItems: "center", whiteSpace: "pre", overflow: "hidden", color: text ? "var(--g-ink)" : "var(--g-ink-3)" }}>
      {text ? <Typed text={text} caret={caret} /> : "Ask anything"}</div>
    <button className="c-send" style={{ background: text ? undefined : "#C9CDC9" }}><Icon name="up" size={18} /></button>
  </div>
);
/** What the owner types. The name turns green once it is a whole word, as a mention does. */
export const Typed = ({ text, caret, size = 1 }: { text: string; caret: number; size?: number }) => {
  const end = text.startsWith("@gluons") ? 7 : 0;
  return <span style={{ whiteSpace: "pre" }}>{end > 0 && <span style={{ color: "#1D7A50", fontWeight: 600 }}>{text.slice(0, end)}</span>}{text.slice(end)}<span style={{ display: "inline-block", width: 2 * size, height: "1.15em", verticalAlign: "-0.2em", marginLeft: 1.5 * size, borderRadius: size, background: "#1D7A50", opacity: caret }} /></span>;
};

const KEYS = ["qwertyuiop", "asdfghjkl", "zxcvbnm"];
/** The iPhone's keyboard, on its way out once the message is sent. */
const Keyboard = ({ up }: { up: number }) => up <= 0.002 ? null : (
  <div style={{ position: "absolute", left: 0, right: 0, bottom: 0, height: 336, transform: `translateY(${(1 - up) * 340}px)`, background: "#D4D7DB", zIndex: 40, borderRadius: "22px 22px 0 0", padding: "14px 4px 0", fontFamily: "-apple-system, BlinkMacSystemFont, sans-serif" }}>
    {KEYS.map((row, i) => <div key={row} style={{ display: "flex", justifyContent: "center", gap: 6, marginBottom: 11, padding: i === 1 ? "0 18px" : 0 }}>
      {i === 2 && <b style={{ width: 44, height: 43, borderRadius: 8, background: "#ABB1BA", marginRight: 6 }} />}
      {row.split("").map((k) => <span key={k} style={{ flex: i === 2 ? "0 0 33px" : 1, height: 43, borderRadius: 8, background: "#fff", boxShadow: "0 1px 0 rgba(0,0,0,.28)", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 23, color: "#000", letterSpacing: 0 }}>{k}</span>)}
      {i === 2 && <b style={{ width: 44, height: 43, borderRadius: 8, background: "#ABB1BA", marginLeft: 6 }} />}
    </div>)}
    <div style={{ display: "flex", gap: 6 }}><b style={{ width: 92, height: 43, borderRadius: 8, background: "#ABB1BA" }} /><b style={{ flex: 1, height: 43, borderRadius: 8, background: "#fff", boxShadow: "0 1px 0 rgba(0,0,0,.28)" }} /><b style={{ width: 92, height: 43, borderRadius: 8, background: "#ABB1BA" }} /></div>
  </div>
);

export const SHEET = 32.25, SIGN = 33.75, TICKS = [34.25, 34.75, 35.25];
const sheetTop = H - places.sheet.height;
const Sheet = ({ beat }: { beat: number }) => {
  const up = settle(beat, SHEET, 10), done = settle(beat, TICKS[2] + 0.25, 14);
  let row = -1, state = -1;
  return <>
    <div style={{ position: "absolute", inset: 0, background: `rgba(14,21,18,${0.32 * up})`, zIndex: 50 }} />
    <div style={{ position: "absolute", left: 0, right: 0, top: sheetTop, zIndex: 51, transform: `translateY(${(1 - up) * (places.sheet.height + 10)}px)` }}>
      {draw(html.sheet, (n) => {
        if (/\bg-state\b/.test(n.cls)) { state++; const p = settle(beat, TICKS[state], 14); return p > 0 ? { props: { className: "c-tick c-tick--lg", style: { transform: `scale(${mix(0.4, 1, p)})`, opacity: p, margin: 0 } }, kids: <Icon name="tick" size={16} width={2.4} /> } : { kids: beat > SIGN ? "Connecting" : "Ready", props: beat > SIGN ? { style: { color: "var(--g-ink-3)" } } : {} }; }
        if (/\bg-tile\b/.test(n.cls)) row++;
        if (/\bc-primary\b/.test(n.cls)) return { props: { style: { opacity: beat > SIGN && done === 0 ? 0.4 : 1 } }, kids: done > 0 ? <><Icon name="tick" size={16} />Done</> : "Continue with one sign-in" };
      })}
    </div>
  </>;
};

const button = places.sheet[".c-primary"];
const chatTaps = (): Tap[] => [
  { b: 12.6, ...spot("country", "country", 12.6) }, { b: 14.1, ...spot("customers", "customers", 14.1) }, { b: 15.15, ...spot("partner", "partner", 15.15) }, { b: 16.15, ...spot("sell", "sell", 16.15) },
  { b: 18.1, ...spot("about", "first", 18.1) }, { b: 19.1, ...spot("about", "designs", 19.1) }, { b: AGREE, ...spot("split", "agree", AGREE) }, { b: 31.9, ...spot("connect", "connect", 31.9) },
  { b: SIGN, x: 196, y: sheetTop + button[1] + 25 },
];

export const Chat = ({ beat }: { beat: number }) => {
  const { rows, scroll } = thread(beat);
  return <div className="c-shell" style={{ position: "absolute", inset: 0, minHeight: 0 }}>
    <div style={{ position: "absolute", inset: 0, transform: `translateY(${-scroll}px)` }}>{rows.map(({ m, y, height, folded, here }) => y - scroll > H || y - scroll + height < 60 ? null : (
      <div key={m.id} className={`c-msg c-msg--${m.side ?? "gluons"}`} style={{ position: "absolute", left: m.side ? undefined : 14, right: 14, width: m.side ? undefined : 365, maxWidth: m.side ? "85%" : undefined, top: y, height: folded > 0 && folded < 1 ? height : undefined, opacity: Math.min(1, here * 1.35), transform: `translateY(${(1 - here) * 22}px)` }}>
        {folded < 0.999 && <div style={{ opacity: 1 - clamp(folded * 2.4), position: folded > 0 ? "absolute" : undefined, width: "100%" }}>{m.open(beat)}</div>}
        {folded > 0 && m.closed && <div style={{ opacity: clamp(folded * 2.4 - 0.7) }}>{m.closed()}</div>}
      </div>
    ))}</div>
    <Top /><Composer /><Keyboard up={1 - settle(beat, 8.1, 9)} />
    {beat > SHEET && <Sheet beat={beat} />}
    <Taps beat={beat} taps={chatTaps()} />
  </div>;
};

export const Store = ({ beat, price = 29, scroll = 0 }: { beat: number; price?: number; scroll?: number }) => (
  <div style={{ position: "absolute", inset: 0, overflow: "hidden", background: "#fff" }}>
    <div style={{ transform: `translateY(${-scroll}px)` }}>{draw(html.store, (n) => /\bs-bar\b/.test(n.cls) ? { props: { style: { position: "relative", transform: `translateY(${scroll}px)`, zIndex: 5 } } } : undefined)}</div>
  </div>
);

export const COUNT = 45.8, FEED = 50, RAISE = 53.5;
const Tabs = ({ on }: { on: number }) => <nav className="g-tabs" style={{ position: "absolute", left: 0, transform: "none", backdropFilter: "none", background: "#F5F6F3" }}>{draw(((html.live[0] as any).kids as any[]).filter((k) => /g-tabs/.test(k.cls)).flatMap((k) => k.kids.slice(1)), (n) => n.tag === "a" ? { props: { "aria-current": n.text === ["Live", "Feed", "You"][on] ? "page" : undefined } } : undefined)}</nav>;
const pageOf = (name: "live" | "feed" | "you") => ({ head: (html[name][0] as any).kids.filter((k: any) => /g-header/.test(k.cls)), body: (html[name][0] as any).kids.filter((k: any) => /g-main/.test(k.cls)) });
const live = pageOf("live"), feed = pageOf("feed"), you = pageOf("you");
const BARS = [0, 0, 58, 58, 87, 203, 145];

/** The three pages, side by side, as the tab bar moves between them. */
export const App = ({ beat, taps, only }: { beat: number; taps: Tap[]; only?: 0 | 2 }) => {
  const toFeed = only === undefined ? settle(beat, FEED, 13) : only ? 1 : 0, toYou = only === 2 ? 1 : 0, on = only ?? (beat >= FEED ? 1 : 0);
  const count = Math.round(551 * (1 - (1 - ramp(beat, COUNT, COUNT + 3)) ** 3)), done = settle(beat, RAISE + 0.15, 11);
  let bar = -1, post = -1;
  const shown = (p: number, from: number) => ({ position: "absolute" as const, inset: 0, opacity: p, transform: `translateX(${from}px)` });
  return <div className="g-app" style={{ position: "absolute", inset: 0, minHeight: 0, padding: 0, overflow: "hidden" }}>
    {toFeed < 0.999 && <div style={shown(1 - clamp(toFeed * 1.8), -toFeed * 60)}><div style={{ height: 121 }} />{draw(live.body, (n) => {
      if (/g-kpi-number/.test(n.cls)) return { kids: `$${count}` };
      if (/g-kpi-caption/.test(n.cls)) return { kids: `${Math.round((count / 551) * 16)} orders` };
      if (n.tag === "i") { bar++; const p = settle(beat, COUNT + 0.15 + bar * 0.17, 9); return { props: { style: { height: `${Math.max(3, (BARS[bar] / 203) * 100 * p)}%` } } }; }
    })}</div>}
    {toFeed > 0.001 && toYou < 0.999 && <div style={shown(clamp(toFeed * 1.6 - 0.5) * (1 - clamp(toYou * 1.8)), (1 - toFeed) * 70 - toYou * 60)}><div style={{ height: 121 }} />{draw(feed.body, (n) => {
      if (/feed-post--/.test(n.cls)) post++;
      if (post === 0 && /feed-decision/.test(n.cls)) return done > 0 ? { props: { className: "", style: { marginLeft: 52, marginTop: 12, height: 62, position: "relative" } }, kids: <>
        <div className="feed-decision" style={{ margin: 0, position: "absolute", inset: 0, opacity: 1 - clamp(done * 2.4) }}><button className="button primary">Raise to $32</button><button className="button secondary">Keep $29</button></div>
        <p className="feed-outcome" style={{ position: "absolute", left: 0, right: 0, margin: 0, opacity: clamp(done * 2.2 - 0.6), transform: `translateY(${(1 - done) * 8}px)` }}><Icon name="tick" size={16} width={2} />Night Owl is $32 in your store preview. You keep 35%.</p></> } : { props: { style: { height: 62, alignItems: "flex-start" } } };
      if (post === 0 && /feed-post-title/.test(n.cls)) return { kids: "Night Owl costs more to print now" };
      if (post === 0 && /feed-needs-you/.test(n.cls) && done > 0.4) return { props: { className: "feed-from" }, kids: "Margins" };
      if (post === 0 && /feed-post--action/.test(n.cls) && done > 0.4) return { props: { className: "feed-post feed-post--regular" } };
    })}</div>}
    {toYou > 0.001 && <div style={shown(clamp(toYou * 1.6 - 0.5), (1 - toYou) * 70)}><div style={{ height: 121 }} />{draw(you.body)}</div>}
    <div style={{ position: "absolute", inset: "0 0 auto" }}>{draw(live.head, (n) => /g-header /.test(n.cls + " ") ? { props: { style: { position: "relative", backdropFilter: "none", background: "#F5F6F3" } } } : undefined)}</div>
    <Tabs on={on} /><Taps beat={beat} taps={taps} />
  </div>;
};

export const Start = ({ text, caret }: { text: string; caret: number }) => (
  <div className="c-shell" style={{ position: "absolute", inset: 0, minHeight: 0 }}><div style={{ position: "absolute", left: 14, right: 14, top: 190 }}>{draw(html.start)}</div><Top /><Composer text={text} caret={caret} /></div>
);
export { W };
