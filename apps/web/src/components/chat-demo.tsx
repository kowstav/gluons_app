"use client";

import Link from "next/link";
import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { countries, countryName } from "@/lib/countries";
import Icon, { GMark } from "./icon";
import { money, Shirts, type StorePreview } from "./storefront";

/*
 * A generic chat assistant with Gluons as a plugin, for demos and for owners whose assistant can't
 * show plugin cards. Every card is a real Gluons API call: goal matching, server-ordered discovery
 * questions, the owner-fit split, simulator connections and the blueprint. The assistant around
 * them is scripted, and the page says so.
 */

type Choice = { id: string; label: string; description?: string };
type Question = { id: string; prompt: string; help?: string | null; input_type: string; choices: Choice[]; suggested_value?: string; min_selected?: number; max_selected?: number; format?: string | null };
type Discovery = {
  discovery_session_id: string; status: string; version: number; archetype_id: string | null; question: Question | null;
  callouts?: { id: string; title: string; message: string; severity: string }[]; pending_acknowledgement?: string[];
};
type FitQuestion = { id: string; prompt: string; choices: Choice[] };
type SplitItem = { id: string; title: string; why: string };
type Fit = { summary: string; split: { gluons: SplitItem[]; you_decide: SplitItem[]; you_do: SplitItem[] }; guardrails: string[] };
type Match = { archetype_id: string; display_name: string; tagline: string };
type Provider = { primary: string; why: string };
type ArchetypeDetail = { display_name: string; recommended_providers: Record<string, Provider>; required_setup_areas: string[] };
type Built = { launch_plan_id: string; automations: { id: string; name: string }[]; checklist: unknown[]; storefront: StorePreview | null };

const PROVIDER_LABELS: Record<string, [string, string, string]> = {
  printful: ["Printful", "Print-on-demand", "printer"], printify: ["Printify", "Print-on-demand", "printer"],
  shopify: ["Shopify", "Storefront", "store"], etsy: ["Etsy", "Marketplace", "store"], stripe: ["Stripe", "Payments", "card"],
  razorpay: ["Razorpay", "Payments", "card"], shippo: ["Shippo", "Shipping", "truck"], klaviyo: ["Klaviyo", "Email", "mail"],
  loop_returns: ["Loop Returns", "Returns", "reply"], paddle: ["Paddle", "Payments", "card"], beehiiv: ["beehiiv", "Newsletter", "mail"],
};
const GOALS = ["@gluons build me an online tshirt store", "@gluons build me an ecom brand"];

type Block = { id: string; who: "user" | "gluons"; node: ReactNode };

function ChipRow({ choices, chosen, onPick, disabled }: { choices: Choice[]; chosen?: string | string[]; onPick: (id: string) => void; disabled?: boolean }) {
  const picked = (id: string) => Array.isArray(chosen) ? chosen.includes(id) : chosen === id;
  const any = Array.isArray(chosen) ? chosen.length > 0 && disabled : chosen !== undefined;
  return <div className="c-chips">{choices.map(choice => <button key={choice.id} type="button" disabled={disabled}
    className={picked(choice.id) ? "c-chip c-chip--on" : any ? "c-chip c-chip--dim" : "c-chip"}
    aria-pressed={picked(choice.id)} title={choice.description} onClick={() => onPick(choice.id)}>{choice.label}</button>)}</div>;
}

/** The saved country is one tap; anywhere else is a list of names, never a code to remember. */
function CountryPicker({ suggested, disabled, onPick }: { suggested?: string; disabled: boolean; onPick: (code: string) => void }) {
  const [listing, setListing] = useState(!suggested);
  const [code, setCode] = useState("");
  if (!listing && suggested) return <div className="c-chips">
    <button type="button" className="c-chip" disabled={disabled} onClick={() => onPick(suggested.toUpperCase())}>{countryName(suggested)}</button>
    <button type="button" className="c-chip" disabled={disabled} onClick={() => setListing(true)}>Another country</button></div>;
  return <form className="c-inline" onSubmit={event => { event.preventDefault(); if (code) onPick(code); }}>
    <select aria-label="Country" value={code} disabled={disabled} onChange={event => setCode(event.target.value)}>
      <option value="" disabled>Choose a country</option>{countries().map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select>
    <button className="c-send-small" disabled={!code || disabled} aria-label="Answer"><Icon name="send" size={16} /></button></form>;
}

function PluginHeader() {
  return <div className="c-plugin"><GMark size={22} /><strong>Gluons</strong><span className="c-tag">plugin</span></div>;
}

export default function ChatDemo({ organizationId, organizationName, ownerName }: { organizationId: string; organizationName: string; ownerName: string }) {
  const [blocks, setBlocks] = useState<Block[]>([]);
  const [draft, setDraft] = useState(GOALS[0]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [sheet, setSheet] = useState<null | { providers: string[]; done: () => void }>(null);
  const end = useRef<HTMLDivElement>(null);
  const lastValue = useRef<unknown>(null);
  const call = <T,>(path: string, options: Parameters<typeof api>[1] = {}) => api<T>(path, { expectedOrganization: organizationId, ...options });

  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [blocks, sheet]);

  const push = (who: Block["who"], node: ReactNode) => setBlocks(existing => [...existing, { id: crypto.randomUUID(), who, node }]);
  const fail = (err: unknown) => { setError((err as Error).message); setBusy(false); };

  async function send(event?: FormEvent) {
    event?.preventDefault();
    const goal = draft.replace(/^@gluons\s*/i, "").trim();
    if (!goal || busy) return;
    setError(""); setBusy(true); setDraft("");
    push("user", <p><span className="c-mention">@gluons</span> {goal}</p>);
    try {
      const matched = await call<{ match: Match | null; alternatives: Match[] }>("/v1/discovery/match", { method: "POST", body: { goal } });
      if (!matched.match) {
        push("gluons", <><PluginHeader /><p>I couldn&apos;t tell which kind of business that is yet. Try &quot;an online tshirt store&quot; or &quot;an ecom brand&quot;.</p></>);
        setBusy(false); return;
      }
      push("gluons", <><PluginHeader /><p>Let&apos;s build it. This fits <strong>{matched.match.display_name}</strong>. A few quick questions, then I&apos;ll set everything up.</p></>);
      await startDiscovery(matched.match.archetype_id);
    } catch (err) { fail(err); }
  }

  async function startDiscovery(archetypeId: string) {
    let state: Discovery;
    try {
      state = await call<Discovery>("/v1/discovery/sessions", { method: "POST", body: { archetype_id: archetypeId }, idempotent: true });
    } catch {
      const open = await call<{ sessions?: Discovery[] } | Discovery[]>("/v1/discovery/sessions");
      const list = Array.isArray(open) ? open : open.sessions || [];
      const resume = list.find(item => item.archetype_id === archetypeId && ["in_progress", "ready_to_materialize"].includes(item.status));
      if (!resume) throw new Error("Finish or let an earlier plan expire before starting another.");
      state = resume;
    }
    setBusy(false);
    next(state, archetypeId);
  }

  function next(state: Discovery, archetypeId: string) {
    if (state.status === "acknowledgement_required" && state.question) return acknowledge(state, archetypeId);
    if (state.status === "in_progress" && state.question) return ask(state, archetypeId);
    if (state.status === "ready_to_materialize" || state.status === "materialized") return askFit(state, archetypeId);
    setError(`This plan stopped at "${state.status}". Start again with a new message.`);
  }

  function ask(state: Discovery, archetypeId: string) {
    const question = state.question!;
    const choices = question.input_type === "boolean" ? [{ id: "true", label: "Yes" }, { id: "false", label: "No" }] : question.choices;
    function Card() {
      const [chosen, setChosen] = useState<string | undefined>();
      const [several, setSeveral] = useState<string[]>([]);
      const [text, setText] = useState(question.suggested_value || "");
      const [given, setGiven] = useState("");
      const country = question.format === "country_code";
      const named = (value: unknown) => Array.isArray(value) ? value.map(id => choices.find(item => item.id === id)?.label || id).join(", ")
        : choices.find(item => item.id === String(value))?.label || (country ? countryName(String(value)) : String(value));
      const multiple = question.input_type === "multi_choice";
      const most = question.max_selected || choices.length;
      const toggle = (id: string) => setSeveral(now => now.includes(id) ? now.filter(item => item !== id) : now.length < most ? [...now, id] : now);
      async function answer(raw: string) {
        setChosen(raw);
        const value = multiple ? several : question.input_type === "boolean" ? raw === "true" : question.input_type === "number" ? Number(raw) : raw;
        lastValue.current = value;
        try {
          const result = await call<Discovery>(`/v1/discovery/sessions/${state.discovery_session_id}/answers`,
            { method: "POST", body: { question_id: question.id, value, expected_version: state.version } });
          // Answered questions fold into one line, so the chat always shows the step that needs the owner.
          setGiven(named(value));
          next(result, archetypeId);
        } catch (err) { setChosen(undefined); fail(err); }
      }
      if (given) return <div className="c-card c-card--answered"><span>{question.prompt}</span><strong>{given}</strong></div>;
      return <div className="c-card">
        <h3>{question.prompt}</h3>
        {question.help && <p className="c-help">{question.help}</p>}
        {multiple ? <><ChipRow choices={choices} chosen={several} disabled={chosen !== undefined} onPick={toggle} />
          <button className="c-primary" disabled={several.length < (question.min_selected || 1) || chosen !== undefined} onClick={() => void answer("several")}>Continue</button></>
          : country ? <CountryPicker suggested={question.suggested_value} disabled={chosen !== undefined} onPick={code => void answer(code)} />
          : choices.length > 0
          ? <ChipRow choices={choices} chosen={chosen} disabled={chosen !== undefined} onPick={id => void answer(id)} />
          : <form className="c-inline" onSubmit={event => { event.preventDefault(); void answer(text.trim()); }}>
            <input aria-label={question.prompt} value={text} onChange={event => setText(event.target.value)} disabled={chosen !== undefined} />
            <button className="c-send-small" disabled={!text.trim() || chosen !== undefined} aria-label="Answer"><Icon name="send" size={16} /></button>
          </form>}
      </div>;
    }
    push("gluons", <Card />);
  }

  function acknowledge(state: Discovery, archetypeId: string) {
    const pending = new Set(state.pending_acknowledgement || []);
    const callouts = (state.callouts || []).filter(item => pending.has(item.id));
    function Card() {
      const [done, setDone] = useState<"" | "ok" | "change">("");
      async function accept() {
        setDone("ok");
        const previous = state.question!;
        try {
          const result = await call<Discovery>(`/v1/discovery/sessions/${state.discovery_session_id}/answers`, {
            method: "POST", body: { question_id: previous.id, value: lastValue.current, expected_version: state.version, acknowledge: [...pending] },
          });
          next(result, archetypeId);
        } catch (err) { setDone(""); fail(err); }
      }
      return <div className="c-card c-card--amber">
        {callouts.map(item => <div key={item.id}><h3>{item.title}</h3><p>{item.message}</p></div>)}
        <div className="c-actions">
          <button className="c-primary" disabled={!!done} onClick={() => void accept()}>{done === "ok" ? "Noted" : "I understand, continue"}</button>
          <button className="c-secondary" disabled={!!done} onClick={() => { setDone("change"); ask({ ...state, status: "in_progress" }, archetypeId); }}>Change my answer</button>
        </div>
      </div>;
    }
    push("gluons", <Card />);
  }
  async function askFit(state: Discovery, archetypeId: string) {
    try {
      const { questions } = await call<{ questions: FitQuestion[] }>(`/v1/archetypes/${archetypeId}/owner-fit`);
      const pairs = [questions.slice(0, 2), questions.slice(2, 4)];
      const answers: Record<string, string> = {};
      const titles = ["Good. Now a bit about you.", "Two more."];
      const askPair = (index: number) => {
        function Card() {
          const [picked, setPicked] = useState<Record<string, string>>({});
          const fired = useRef(false);
          const finished = pairs[index].every(question => picked[question.id]);
          useEffect(() => {
            if (!finished || fired.current) return;
            fired.current = true;
            Object.assign(answers, picked);
            if (index + 1 < pairs.length) askPair(index + 1); else void assess(state, archetypeId, answers);
            // eslint-disable-next-line react-hooks/exhaustive-deps
          }, [finished]);
          if (finished) return <div className="c-card c-card--answered">{pairs[index].map(question => <div key={question.id}><span>{question.prompt}</span>
            <strong>{question.choices.find(choice => choice.id === picked[question.id])?.label}</strong></div>)}</div>;
          return <div className="c-card"><h3>{titles[index]}</h3>
            {pairs[index].map(question => <div key={question.id} className="c-field">
              <span className="c-label">{question.prompt}</span>
              <ChipRow choices={question.choices} chosen={picked[question.id]}
                onPick={id => setPicked(existing => ({ ...existing, [question.id]: id }))} />
            </div>)}
          </div>;
        }
        push("gluons", <Card />);
      };
      askPair(0);
    } catch (err) { fail(err); }
  }

  async function assess(state: Discovery, archetypeId: string, answers: Record<string, string>) {
    try {
      const fit = await call<Fit>(`/v1/archetypes/${archetypeId}/owner-fit`, { method: "POST", body: { answers } });
      push("gluons", <div className="c-card c-reading"><span className="c-muted-title">Reading your answers</span>
        <ul>{[fit.summary, ...fit.guardrails.slice(0, 2)].map(line => <li key={line}><span className="c-tick"><Icon name="check" size={13} /></span>{line}</li>)}</ul>
      </div>);
      function Split() {
        const [agreed, setAgreed] = useState(false);
        return <div className="c-card"><h3>Here&apos;s how we split the work</h3>
          <div className="c-split">
            <div className="c-col c-col--you"><strong>You decide</strong>
              {fit.split.you_decide.map(item => <span key={item.id} title={item.why}>{item.title}</span>)}
              {fit.split.you_do.length > 0 && <><strong className="c-sub">You do</strong>{fit.split.you_do.map(item => <span key={item.id} title={item.why}>{item.title}</span>)}</>}
            </div>
            <div className="c-col c-col--gluons"><strong>Gluons handles</strong>
              {fit.split.gluons.map(item => <span key={item.id} title={item.why}>{item.title}</span>)}
            </div>
          </div>
          <button className={agreed ? "c-primary c-primary--done" : "c-primary"} disabled={agreed}
            onClick={() => { setAgreed(true); void connect(state, archetypeId); }}>{agreed ? <><Icon name="check" size={16} />Agreed</> : "Sounds good"}</button>
        </div>;
      }
      push("gluons", <Split />);
    } catch (err) { fail(err); }
  }

  async function connect(state: Discovery, archetypeId: string) {
    try {
      const detail = await call<ArchetypeDetail>(`/v1/archetypes/${archetypeId}`);
      const providers = [...new Set(detail.required_setup_areas.map(area => detail.recommended_providers[area]?.primary).filter(Boolean))] as string[];
      function Card() {
        const [connected, setConnected] = useState(false);
        return <div className="c-card"><h3>Connect your services</h3>
          <p className="c-help">One sign-in for everything. Gluons only reads until you approve an action.</p>
          <div className="c-services">{providers.map(provider => { const [label, , icon] = PROVIDER_LABELS[provider] || [provider, "", "link"];
            return <span key={provider} className="c-service"><span className="g-tile"><Icon name={icon} size={20} /></span>{label}</span>; })}</div>
          <button className={connected ? "c-primary c-primary--done" : "c-primary"} disabled={connected}
            onClick={() => setSheet({ providers, done: () => { setConnected(true); void build(state); } })}>
            {connected ? <><Icon name="check" size={16} />All set</> : "Connect all"}</button>
        </div>;
      }
      push("gluons", <Card />);
    } catch (err) { fail(err); }
  }

  async function build(state: Discovery) {
    setBusy(true);
    const steps = ["Launch plan", "Store setup limited to your services", "Automations, paused until you approve", "A practice run that sends nothing"];
    function Card({ built }: { built: Built | null }) {
      return <div className="c-card"><h3>{built ? "Your store is set up" : "Setting up your store"}</h3>
        <ul className="c-build">{steps.map((step, index) => <li key={step}>
          {built ? <span className="c-tick"><Icon name="check" size={13} /></span> : <span className="c-spinner" aria-hidden="true" />}
          {index === 2 && built ? `${built.automations.length} automations, paused until you approve` : step}
        </li>)}</ul>
      </div>;
    }
    const id = crypto.randomUUID();
    setBlocks(existing => [...existing, { id, who: "gluons", node: <Card built={null} /> }]);
    try {
      const built = await call<Built>(`/v1/discovery/sessions/${state.discovery_session_id}/materialize`, { method: "POST", idempotent: true });
      setBlocks(existing => existing.map(block => block.id === id ? { ...block, node: <Card built={built} /> } : block));
      const shop = built.storefront;
      if (shop) push("gluons", <div className="c-card c-shop"><h3>{shop.name}</h3>
        <p className="c-help">A preview of your store. Nothing is published yet.</p>
        <ul>{shop.products.map(item => <li key={item.id}><Shirts designs={[item.id]} size="s" /><span>{item.name.replace(/ tee$/, "")}</span><b>{money(item.price, shop.currency)}</b></li>)}</ul>
        <Link className="c-secondary" href={`/store/${shop.launch_plan_id}`}>See your store</Link>
      </div>);
      push("gluons", <div className="c-card c-result"><h3>Ready when you are</h3>
        <p>Your plan has {built.checklist.length} steps over 30 days. Gluons will post updates to your feed and ask before anything goes out.</p>
        <Link className="c-primary" href="/live">Open Gluons</Link>
      </div>);
    } catch (err) { fail(err); }
    finally { setBusy(false); }
  }

  return <div className="c-shell">
    <header className="c-top">
      <Link className="c-top-icon" href="/live" aria-label="Leave the demo chat"><Icon name="back" size={22} /></Link>
      <strong>New chat</strong>
      <span className="c-demo-label" title="The assistant is scripted. Every Gluons card calls the real Gluons API.">Demo assistant</span>
    </header>
    <div className="c-thread" aria-live="polite">
      {blocks.length === 0 && <div className="c-empty">
        <GMark size={44} /><h1>What do you want to build?</h1>
        <p>Type <span className="c-mention">@gluons</span> and a goal. Gluons asks a few questions, splits the work with you and sets it up.</p>
        <div className="c-suggestions">{GOALS.map(goal => <button key={goal} type="button" onClick={() => setDraft(goal)}>{goal}</button>)}</div>
        <p className="c-fine">Signed in to {organizationName || "your business"} as {ownerName}. Connections in this demo are offline simulators.</p>
      </div>}
      {blocks.map(block => <div key={block.id} className={`c-msg c-msg--${block.who}`}>{block.node}</div>)}
      {error && <div className="c-error" role="alert">{error}</div>}
      <div ref={end} className="c-end" />
    </div>
    <form className="c-composer" onSubmit={send}>
      {draft.startsWith("@") && draft.length < 9 && <div className="c-mentions" role="listbox" aria-label="Plugins">
        <button type="button" role="option" aria-selected="true" onClick={() => setDraft("@gluons ")}><GMark size={30} />
          <span><strong>Gluons</strong><span>Build and run your business</span></span></button>
      </div>}
      <input aria-label="Message" placeholder="Ask anything" value={draft} onChange={event => setDraft(event.target.value)} />
      <button className="c-send" disabled={busy || !draft.trim()} aria-label="Send"><Icon name="send" size={18} /></button>
    </form>
    {sheet && <ConnectSheet providers={sheet.providers} business={organizationName} owner={ownerName} organizationId={organizationId}
      onDone={() => { const done = sheet.done; setSheet(null); done(); }} onClose={() => setSheet(null)} />}
  </div>;
}

function ConnectSheet({ providers, business, owner, organizationId, onDone, onClose }: {
  providers: string[]; business: string; owner: string; organizationId: string; onDone: () => void; onClose: () => void;
}) {
  const [state, setState] = useState<Record<string, "ready" | "working" | "done" | "later">>({});
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const finished = providers.every(provider => state[provider] === "done" || state[provider] === "later");
  async function connectAll() {
    setRunning(true); setError("");
    for (const provider of providers) {
      setState(existing => ({ ...existing, [provider]: "working" }));
      try {
        await api(`/v1/providers/${provider}/simulator-connection`, { method: "POST", expectedOrganization: organizationId });
        setState(existing => ({ ...existing, [provider]: "done" }));
      } catch {
        setState(existing => ({ ...existing, [provider]: "later" }));
      }
    }
    setRunning(false);
  }
  return <div className="c-sheet-backdrop" role="dialog" aria-modal="true" aria-label="Connect once">
    <div className="c-sheet">
      <span className="c-grabber" />
      <div className="c-sheet-title"><GMark size={34} /><h2>Connect once</h2>
        <button className="c-close" aria-label="Close" onClick={onClose}><Icon name="close" size={18} /></button></div>
      <p className="c-help">Gluons connects these for you. Check the details and continue.</p>
      <div className="c-form">
        <div><span>Business</span><strong>{business}</strong></div>
        <div><span>Owner</span><strong>{owner}</strong></div>
      </div>
      <ul className="g-rows">{providers.map(provider => {
        const [label, kind, icon] = PROVIDER_LABELS[provider] || [provider, "Service", "link"];
        const status = state[provider] || "ready";
        return <li key={provider}><span className="g-tile"><Icon name={icon} size={20} /></span>
          <div><strong>{label}</strong><span>{status === "later" ? "Needs your own sign-in, later on You" : `${kind} · simulator`}</span></div>
          {status === "done" ? <span className="c-tick c-tick--lg"><Icon name="check" size={15} /></span>
            : status === "working" ? <span className="c-spinner" aria-label="Connecting" />
            : status === "later" ? <span className="g-state g-state--later">Later</span> : <span className="g-state">Ready</span>}
        </li>;
      })}</ul>
      {error && <p className="c-error">{error}</p>}
      {finished
        ? <button className="c-primary" onClick={onDone}><Icon name="check" size={16} />Done</button>
        : <button className="c-primary" disabled={running} onClick={() => void connectAll()}>{running ? "Connecting…" : "Continue with one sign-in"}</button>}
      <p className="c-fine">Demo: Gluons connects offline simulators here. With real accounts, each service asks you to sign in once.</p>
    </div>
  </div>;
}
