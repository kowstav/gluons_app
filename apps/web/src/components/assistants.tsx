"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import Icon from "./icon";

type Assistant = { id: string; display_name: string; status: string };
type Request = { id: string; client_id: string; client_name: string; organization_name: string; scopes: string[]; redirect_uri: string; expires_at: string };

// Each app calls the same thing by another name, so the steps use the words on its own screen.
const APPS = [
  { id: "chatgpt", name: "ChatGPT", steps: ["Open Plugins, then + and Add custom MCP server.", "Name it Gluons, paste the address and choose OAuth.", "Sign in to Gluons and allow access."],
    start: "@gluons build me an online tshirt store", help: "https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt",
    note: "ChatGPT decides which plans can add and use custom plugins." },
  { id: "claude", name: "Claude", steps: ["Open Customize, then Connectors, + Add and Add custom connector.", "Paste the address, choose OAuth and select Add.", "Sign in to Gluons and allow access."],
    start: "Use Gluons to build me an online tshirt store", help: "https://support.claude.com/en/articles/11175166", note: "Added on the web, it also works in Claude on iPhone." },
  { id: "gemini", name: "Gemini", steps: ["Open Settings, then Connected Apps and Add a custom app.", "Paste the address and select Next.", "Sign in to Gluons and allow access."],
    start: "@gluons build me an online tshirt store", help: "https://support.google.com/gemini/answer/17209137", note: "Google offers custom apps to adults in the US with a personal account." },
];

const CAN: Record<string, string> = {
  "gluons.read": "See your plans, updates and results",
  "gluons.plan": "Ask you questions, and save plans and drafts",
  "gluons.tasks": "Pause and resume work, and mark alerts as seen",
  "gluons.connections": "Start connecting a service. You sign in to it yourself",
  "gluons.approvals": "Answer low-risk approval requests for you",
  "gluons.activate": "Turn on automations whose rules you signed",
  "gluons.models": "Choose which AI models your work uses",
  "gluons.alert_settings": "Change who gets which alerts",
};

function Bar({ title }: { title: string }) {
  return <div className="s-bar s-bar--plain"><Link href="/profile" aria-label="Back to You"><Icon name="back" size={20} /></Link><span>{title}</span></div>;
}

/** The one thing to set up before the first chat: an address, and where to paste it. */
export function AddToChat({ organizationId }: { organizationId: string }) {
  const [data, setData] = useState<{ address: string; assistants: Assistant[] } | null>(null);
  const [error, setError] = useState("");
  const [chosen, setChosen] = useState(APPS[0]);
  const [copied, setCopied] = useState("");
  useEffect(() => {
    let current = true;
    api<{ address: string; assistants: Assistant[] }>("/v1/assistants", { expectedOrganization: organizationId })
      .then(value => { if (current) setData(value); }).catch(err => { if (current) setError((err as Error).message); });
    return () => { current = false; };
  }, [organizationId]);
  async function copy(text: string) {
    try { await navigator.clipboard.writeText(text); setCopied(text); } catch { setCopied(""); }
  }
  const linked = data?.assistants.filter(item => item.status === "active") || [];
  return <main id="main-content" className="s-page a-page">
    <Bar title="You" />
    <h1>Add Gluons to your chat</h1>
    <p className="a-lead">Once. After that you type @gluons and say what you want to build.</p>
    {error && <p className="a-note" role="alert">{error}</p>}
    {data && !data.address.startsWith("https://") && <p className="a-note" role="note">This copy of Gluons runs only on this computer. Chat apps need a public address, which <code>scripts/public_demo.py</code> can give it for a while.</p>}
    <section className="a-address" aria-label="Your Gluons address">
      <span>Your Gluons address</span>
      <code>{data ? data.address : "…"}</code>
      <button type="button" className="c-primary" disabled={!data} onClick={() => data && void copy(data.address)}>{copied && copied === data?.address ? <><Icon name="check" size={17} />Copied</> : "Copy address"}</button>
    </section>
    <div className="a-apps" role="group" aria-label="Your chat app">{APPS.map(item =>
      <button key={item.id} type="button" aria-pressed={item.id === chosen.id} onClick={() => setChosen(item)}>{item.name}</button>)}</div>
    <ol className="a-steps">{chosen.steps.map(step => <li key={step}><span>{step}</span></li>)}
      <li><span>In a new chat, type:<button type="button" className="a-say" onClick={() => void copy(chosen.start)} aria-label={`Copy: ${chosen.start}`}>{chosen.start}{copied === chosen.start && <Icon name="check" size={15} />}</button></span></li></ol>
    <p className="a-fine">{chosen.note} <a href={chosen.help} target="_blank" rel="noreferrer">{chosen.name}’s own guide</a></p>
    {linked.length > 0 && <section className="a-linked" aria-label="Connected assistants"><h2>Connected</h2><ul>{linked.map(item =>
      <li key={item.id}><Icon name="check" size={16} /><span>{item.display_name}</span></li>)}</ul><Link href="/security">Manage or disconnect</Link></section>}
  </main>;
}

/** Where someone lands after signing in, as a person would say it. A phone app or a program on this computer has no website to name. */
function returnsTo(address: string) {
  try {
    const url = new URL(address);
    if (["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) return "an app on this computer";
    return url.protocol === "https:" ? url.hostname : `an app (${url.protocol.replace(":", "")})`;
  } catch { return address; }
}

/** Sign-in requests last ten minutes and work once. The protocol's own error says so in words for programs. */
const reason = (err: unknown) => err instanceof ApiError && err.status === 400
  ? "This request was already used or ran out of time. Start again from your chat app." : (err as Error).message;

/** The last step in the chat app: what it may do, what it may not, and where this leads. The name is whatever the app calls itself. */
export function AssistantConsent({ organizationId }: { organizationId: string }) {
  const [request, setRequest] = useState<Request | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("request_id") || "";
    let current = true;
    const read = id ? api<Request>(`/v1/assistants/consent/${encodeURIComponent(id)}`, { expectedOrganization: organizationId }) : Promise.reject(new Error("Start from your chat app, so Gluons knows which one is asking."));
    read.then(value => { if (current) setRequest(value); }).catch(err => { if (current) setError(reason(err)); });
    return () => { current = false; };
  }, [organizationId]);
  async function decide(approve: boolean) {
    if (!request) return;
    setBusy(true); setError("");
    try {
      const { redirect_url } = await api<{ redirect_url: string }>(`/v1/assistants/consent/${encodeURIComponent(request.id)}`, { method: "POST", body: { approve }, expectedOrganization: organizationId });
      const target = new URL(redirect_url);
      if (!["https:", "http:"].includes(target.protocol)) throw new Error("Unsupported assistant callback URL.");
      window.location.assign(target.toString());
    } catch (err) { setError(reason(err)); setBusy(false); }
  }
  if (!request) return <main id="main-content" className="s-page a-page a-page--plain">
    {error ? <div className="s-missing" role="alert"><h1>Nothing to allow here</h1><p>{error}</p><Link className="c-secondary" href="/add-to-chat">Add Gluons to your chat</Link></div>
      : <p className="stream-status" role="status">Checking who’s asking…</p>}
  </main>;
  const place = returnsTo(request.redirect_uri);
  return <main id="main-content" className="s-page a-page a-page--plain">
    <span className="g-mark a-mark" aria-hidden="true">g</span>
    <h1>Let “{request.client_name}” use Gluons?</h1>
    <p className="a-lead">For {request.organization_name}, until you disconnect it.</p>
    <section className="a-can"><h2>It can</h2><ul>{request.scopes.map(scope => <li key={scope}><Icon name="check" size={16} /><span>{CAN[scope] || scope}</span></li>)}</ul></section>
    <section className="a-can a-can--not"><h2>It can’t</h2><ul>
      <li><Icon name="close" size={16} /><span>See your passwords or service keys</span></li>
      <li><Icon name="close" size={16} /><span>Spend, publish or message customers beyond the rules you signed</span></li></ul></section>
    <p className="a-note">This sends you back to <strong>{place}</strong>. Apps choose their own names, so continue only if you just started this there.</p>
    {error && <p className="a-note" role="alert">{error}</p>}
    <div className="a-actions">
      <button type="button" className="c-primary" disabled={busy} onClick={() => void decide(true)}>{busy ? "One moment…" : "Allow"}</button>
      <button type="button" className="c-secondary" disabled={busy} onClick={() => void decide(false)}>Don’t allow</button>
    </div>
    <details className="a-details"><summary>Technical details</summary><dl>
      <div><dt>Client</dt><dd>{request.client_id} (name not verified)</dd></div>
      <div><dt>Goes back to</dt><dd>{request.redirect_uri}</dd></div>
      <div><dt>Permissions</dt><dd>{request.scopes.join(", ")}</dd></div>
      <div><dt>Expires</dt><dd>{new Date(request.expires_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</dd></div></dl></details>
  </main>;
}
