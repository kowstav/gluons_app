import React from "react";
import { Icon, Mark } from "./icons";
import { clamp, mix, settle } from "./time";

/** One line of the conversation. The words and class names are the product's own, from its running demo. */
export type Message = {
  id: string; at: number; until?: number; side?: "user";
  /** When the owner answers, the question folds into its answer. */
  answered?: number;
  open: (beat: number) => React.ReactNode; closed?: () => React.ReactNode;
};

const Chip = ({ children, on, dim, tap }: { children: React.ReactNode; on?: number; dim?: number; tap?: string }) => {
  const p = clamp(on ?? 0);
  return <button data-tap={tap} className="c-chip" style={{ opacity: mix(1, 0.35, clamp(dim ?? 0)), background: p > 0.5 ? "var(--g-ink)" : "#fff", color: p > 0.5 ? "#fff" : "var(--g-ink)", borderColor: p > 0.5 ? "var(--g-ink)" : undefined }}>{children}</button>;
};

const question = (id: string, at: number, answered: number, title: string, help: string | null, choices: string[], pick: number): Message => ({
  id, at, answered,
  open: (beat) => { const p = settle(beat, answered - 0.42, 30); return (
    <div className="c-card"><h3>{title}</h3>{help && <p className="c-help">{help}</p>}
      <div className="c-chips">{choices.map((c, i) => <Chip key={c} tap={i === pick ? id : undefined} on={i === pick ? p : 0} dim={i === pick ? 0 : p}>{c}</Chip>)}</div></div>
  ); },
  closed: () => <div className="c-card c-card--answered"><span>{title}</span><strong>{choices[pick]}</strong></div>,
});

const Tick = () => <span className="c-tick"><Icon name="tick" size={13} /></span>;
const Rows = ({ from, beat, items, step = 0.25 }: { from: number; beat: number; items: string[]; step?: number }) => <>{items.map((text, i) => {
  const p = settle(beat, from + i * step, 11);
  return <span key={text} style={{ opacity: p, transform: `translateY(${mix(10, 0, p)}px)` }}>{text}</span>;
})}</>;

export const AGREE = 30, CONNECT = 31.5;
export const messages: Message[] = [
  { id: "ask", at: 8, side: "user", open: () => <p><span className="c-mention">@gluons</span> build me an online tshirt store</p> },
  { id: "thinking", at: 8.75, until: 9.6, open: (beat) => { const x = ((beat * 0.55) % 1) * 220 - 60; return (
    <p style={{ margin: 0, color: "transparent", backgroundImage: `linear-gradient(90deg,#A4ACA7 ${x - 40}px,#2B332F ${x}px,#A4ACA7 ${x + 40}px)`, WebkitBackgroundClip: "text", backgroundClip: "text" }}>Thinking</p>
  ); } },
  { id: "intro", at: 9.95, open: (beat) => { const words = "Let's build it. This fits Print-on-Demand Merch & Apparel. A few quick questions, then I'll set everything up.".split(" "); return (<>
    <div className="c-plugin"><Mark size={22} /><strong>Gluons</strong><span className="c-tag">plugin</span></div>
    <p>{words.map((w, i) => <span key={i} style={{ opacity: clamp((beat - 10.2 - i * 0.055) * 6), fontWeight: i > 4 && i < 9 ? 700 : undefined }}>{w} </span>)}</p>
  </>); } },
  question("country", 11.5, 13, "Which country do you pay tax in?", "It decides which payment providers you can use and what export paperwork you need.", ["United States", "Another country"], 0),
  question("customers", 13, 14.5, "Where will most of your customers be?", null, ["In my own country", "Abroad, mainly the US, EU or worldwide", "Both at home and abroad"], 0),
  question("partner", 14.5, 15.5, "Which print-on-demand partner will make and ship your products?", null, ["Printful", "Printify"], 0),
  question("sell", 15.5, 16.5, "Where will you sell?", null, ["My own Shopify store", "Etsy", "Both Shopify and Etsy"], 0),
  { id: "about", at: 16.5, answered: 20.25,
    open: (beat) => { const a = settle(beat, 18.1, 30), b = settle(beat, 19.1, 30); return (
      <div className="c-card"><h3>Good. Now a bit about you.</h3>
        <div className="c-field"><span className="c-label">Have you sold online before?</span><div className="c-chips"><Chip tap="first" on={a}>Never, this is my first time</Chip><Chip dim={a}>A little, on a marketplace or social</Chip><Chip dim={a}>Yes, I've run a store</Chip></div></div>
        <div className="c-field"><span className="c-label">Do you have the designs or content ready?</span><div className="c-chips"><Chip tap="designs" on={b}>Yes, I have them</Chip><Chip dim={b}>Not yet, but I can make them</Chip><Chip dim={b}>I'll need help with that</Chip></div></div></div>
    ); },
    closed: () => <div className="c-card c-card--answered"><div><span>Have you sold online before?</span><strong>Never, this is my first time</strong></div><div><span>Do you have the designs or content ready?</span><strong>Yes, I have them</strong></div></div> },
  { id: "reading", at: 20.25, open: (beat) => (
    <div className="c-card c-reading"><span className="c-muted-title">Reading your answers</span><ul>{[
      "You're a first-time seller with your own designs ready, with 5 to 10 hours a week.",
      "Nothing is published, sent to customers or paid for without your approval.",
      "Connecting an account lets Gluons read it. Acting needs a separate approval with a spending limit."].map((text, i) => {
        const p = settle(beat, 20.75 + i * 0.5, 11); return <li key={i} style={{ opacity: p, transform: `translateY(${mix(8, 0, p)}px)` }}><Tick />{text}</li>; })}</ul></div>
  ) },
  { id: "split", at: 23, open: (beat) => { const done = beat > AGREE; return (
    <div className="c-card"><h3>Here's how we split the work</h3><div className="c-split">
      <div className="c-col c-col--you" data-tap="you"><strong>You decide</strong><Rows beat={beat} from={23.6} items={["Connect the print partner", "Order physical samples of each design", "Publish a custom-goods returns policy that keeps fault rights", "Connect the storefront or marketplace", "Publish listings after sample approval"]} />
        <strong className="c-sub">You do</strong><Rows beat={beat} from={25} items={["Prepare 5-10 designs and pick blanks", "Create mockups from approved samples"]} /></div>
      <div className="c-col c-col--gluons" data-tap="handles"><strong>Gluons handles</strong><Rows beat={beat} from={25.75} step={0.3} items={["Set the seasonal order cutoff", "Plan design posts for review", "Re-check blank costs against margin", "Review returns handling in a practice run", "Review shipping exceptions"]} /></div>
    </div><button data-tap="agree" className={done ? "c-primary c-primary--done" : "c-primary"}>{done ? <><Icon name="tick" size={16} />Agreed</> : "Sounds good"}</button></div>
  ); } },
  { id: "connect", at: 30.4, open: () => (
    <div className="c-card"><h3>Connect your services</h3><p className="c-help">One sign-in for everything. Gluons only reads until you approve an action.</p>
      <div className="c-services">{([["print", "Printful"], ["shop", "Shopify"], ["card", "Stripe"]] as const).map(([icon, name]) => <span key={name} className="c-service"><span className="g-tile"><Icon name={icon} size={20} /></span>{name}</span>)}</div>
      <button data-tap="connect" className="c-primary">Connect all</button></div>
  ) },
];
