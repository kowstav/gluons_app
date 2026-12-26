"use client";

import { ReactNode, useState } from "react";
import { Row } from "@/lib/api";
import { Tag } from "./business-ui";

/** Turns stored records into words, amounts and dates. The stored record stays one tap away, unchanged. */

const WORDS: Record<string, string> = {
  sku: "Item", unit_price_minor: "Price each", quantity: "Quantity", items: "Items", delivery_date: "Delivery date", requires_approval_for: "Asks you before",
  allowed_actions: "May do", connection_ids: "Accounts it may use", spend_limit_minor_per_month: "Monthly limit", per_action_limit_minor: "Limit per action",
  auto_limits: "May do without asking", resource_filters: "Only for", allowed_recipients: "Recipients", data_disclosures: "Shares", expires_at: "Expires",
  max_amount_minor: "Up to", would_escalate: "Asks a person", simulated: "Test only", source_hash: "Fingerprint of the original message",
  provider_object_id: "Record number", grand_total: "Total", docstatus: "Document state",
};
const ACTIONS: Record<string, string> = {
  "erp.order.create": "Create an order", "email.send": "Send an email", "email.reply": "Reply to an email",
};
const SYSTEMS: Record<string, string> = { erpnext: "ERPNext", whatsapp_business: "WhatsApp Business", elevenlabs: "ElevenLabs", tiktok_shop: "TikTok Shop",
  calcom: "Cal.com", cjdropshipping: "CJ Dropshipping", amazon_sp_api: "Amazon", stripe_connect: "Stripe" };
const DATE = /^\d{4}-\d{2}-\d{2}(T[\d:.]+(Z|[+-]\d{2}:\d{2})?)?$/;

export const sentence = (text: string) => text ? text[0].toUpperCase() + text.slice(1) : text;
export const words = (key: string) => WORDS[key] ?? sentence(key.replace(/_(minor|usd|at)$/, "").replaceAll("_", " ").replaceAll(".", " "));
export const actionName = (action: unknown) => ACTIONS[String(action)] ?? sentence(String(action ?? "").split(".").reverse().join(" ").replaceAll("_", " "));

export const systemName = (provider: unknown) => SYSTEMS[String(provider)] ?? sentence(String(provider ?? "the provider").replaceAll("_", " "));

/** One line of a run's history, as someone would say it. */
export function eventName(event: Row): string {
  const data = (event.data && typeof event.data === "object" ? event.data : {}) as Row, type = String(event.type);
  const known: Record<string, string> = { "run.created": "Request received", "run.running": "Work started", "run.completed": "Finished", "run.failed": "Stopped with a problem",
    "action.waiting_approval": `Asked for approval: ${actionName(data.action).toLowerCase()}`,
    "action.executed": `${data.verified ? "Sent and confirmed" : "Sent, not confirmed yet"}: ${actionName(data.action).toLowerCase()}` };
  if (type === "step.completed" && data.node) return `Done: ${String(data.node).replaceAll("_", " ")}`;
  return known[type] ?? sentence(type.replaceAll(/[._]/g, " "));
}

export function amount(minor: number, currency = "USD") {
  try {
    const format = new Intl.NumberFormat(undefined, { style: "currency", currency });
    return format.format(minor / 10 ** (format.resolvedOptions().maximumFractionDigits ?? 2));
  } catch { return `${minor / 100} ${currency}`; }
}
export const dollars = (value: unknown) => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 4 }).format(Number(value || 0));
export const when = (value: unknown) => value ? new Date(String(value)).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "Not yet";

const isRow = (value: unknown): value is Row => Boolean(value) && typeof value === "object" && !Array.isArray(value);
const empty = (value: unknown) => value === null || value === undefined || value === "" || (Array.isArray(value) && !value.length) || (isRow(value) && !Object.keys(value).length);
const simple = (value: unknown) => !Array.isArray(value) && !isRow(value);

function plain(key: string, value: unknown, currency: string): string {
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number" && /(^|_)minor(_|$)/.test(key)) return amount(value, currency);
  if (/_usd$/.test(key) && Number.isFinite(Number(value))) return dollars(value);
  if (typeof value === "string") {
    if (DATE.test(value)) return value.length === 10 ? new Date(`${value}T12:00:00`).toLocaleDateString(undefined, { dateStyle: "medium" }) : when(value);
    if (/actions?$|_for$/.test(key)) return actionName(value);
  }
  return String(value);
}

function Value({ name, value, currency }: { name: string; value: unknown; currency: string }) {
  if (simple(value)) return <>{plain(name, value, currency)}</>;
  if (isRow(value)) return <Facts value={value} currency={currency} />;
  const list = value as unknown[];
  if (list.every(simple)) return <>{list.map(item => plain(name, item, currency)).join(", ")}</>;
  const rows = list.filter(isRow);
  const columns = [...new Set(rows.flatMap(row => Object.keys(row).filter(key => !empty(row[key]))))];
  if (columns.length > 4 || rows.some(row => columns.some(key => !empty(row[key]) && !simple(row[key])))) {
    return <ul className="r-list">{rows.map((row, at) => <li key={at}><Facts value={row} currency={currency} /></li>)}</ul>;
  }
  return <div className="r-scroll"><table className="r-table"><thead><tr>{columns.map(key => <th key={key} scope="col">{words(key)}</th>)}</tr></thead>
    <tbody>{rows.map((row, at) => <tr key={at}>{columns.map(key => <td key={key}>{empty(row[key]) ? "" : plain(key, row[key], currency)}</td>)}</tr>)}</tbody></table></div>;
}

/** Empty fields are left out. `hide` names fields already shown elsewhere on the same card. */
export function Facts({ value, currency, hide = [] }: { value: Row; currency?: string; hide?: string[] }) {
  const unit = currency ?? (typeof value.currency === "string" ? value.currency : "USD");
  const entries = Object.entries(value).filter(([key, item]) => !hide.includes(key) && !empty(item) && key !== "currency");
  if (!entries.length) return <p className="t-muted">Nothing recorded.</p>;
  return <dl className="r-facts">{entries.map(([key, item]) => <div key={key} className={simple(item) || (Array.isArray(item) && item.every(simple)) ? "" : "r-wide"}>
    <dt>{key in ACTIONS ? ACTIONS[key] : words(key)}</dt><dd><Value name={key} value={item} currency={unit} /></dd></div>)}</dl>;
}

export function StoredRecord({ value, label = "Stored record" }: { value: unknown; label?: string }) {
  return <details className="t-more"><summary>{label}</summary><pre className="r-stored" tabIndex={0} aria-label={label}>{JSON.stringify(value, null, 2)}</pre></details>;
}

/** What changes if this goes ahead: only the fields that differ, or the whole new record. */
export function Change({ before, after, currency }: { before: unknown; after: unknown; currency?: string }) {
  if (!isRow(after)) return empty(after) ? <p className="t-muted">No preview was recorded for this action.</p> : <StoredRecord value={after} label="What will be sent" />;
  if (!isRow(before) || empty(before)) return <Facts value={after} currency={currency} hide={["reference"]} />;
  const unit = currency ?? String(after.currency ?? before.currency ?? "USD");
  const keys = [...new Set([...Object.keys(before), ...Object.keys(after)])].filter(key => JSON.stringify(before[key]) !== JSON.stringify(after[key]));
  if (!keys.length) return <p className="t-muted">The record stays the same.</p>;
  return <dl className="r-facts">{keys.map(key => <div key={key} className="r-wide"><dt>{words(key)}</dt><dd className="r-change">
    <span><small>Now</small>{empty(before[key]) ? "Nothing" : <Value name={key} value={before[key]} currency={unit} />}</span>
    <span><small>After</small>{empty(after[key]) ? "Removed" : <Value name={key} value={after[key]} currency={unit} />}</span></dd></div>)}</dl>;
}

const PLACE: Record<string, string> = { simulator: "Simulator", sandbox: "Test account", staging: "Test account", production: "Live account" };
const RESULT: Record<string, [string, "green" | "amber" | "red" | "neutral"]> = {
  preview: ["Preview only", "neutral"], pending: ["Checking", "neutral"], uncertain: ["Not confirmed", "amber"],
  not_applied: ["Did not happen", "neutral"], failed: ["Refused by the provider", "red"], succeeded: ["Not confirmed", "amber"],
};

/** Where a write goes or went. Nothing when the record never leaves Gluons. */
export function Place({ environment }: { environment: unknown }) {
  const label = PLACE[String(environment)];
  return label ? <Tag tone={environment === "production" ? "green" : "amber"}>{label}</Tag> : null;
}

/** A receipt says what happened, where, and how Gluons knows. */
export function Receipt({ value, link }: { value: Row; link?: ReactNode }) {
  const place = PLACE[String(value.environment)] ?? sentence(String(value.environment ?? "Unknown place"));
  const system = systemName(value.provider);
  const [state, tone] = value.verified ? ["Confirmed", "green" as const] : RESULT[String(value.status)] ?? [sentence(String(value.status).replaceAll("_", " ")), "neutral" as const];
  const known = value.verified ? `Gluons read it back from ${system} on ${when(value.verified_at)}.`
    : value.status === "preview" ? "Nothing was sent. This is what would have happened."
    : value.status === "not_applied" ? `${system} did not make this change.`
    : value.status === "failed" ? `${system} refused this. Nothing was changed.`
    : value.status === "pending" ? `Waiting for ${system} to answer.`
    : `${system} has not confirmed this yet. Gluons checks before it tries again, so it cannot happen twice.`;
  const readback = isRow(value.readback) ? value.readback : {};
  return <article className="r-receipt" aria-label={`Receipt: ${actionName(value.action)}`}>
    <div className="r-head"><strong>{actionName(value.action)}</strong><Tag tone={tone}>{state}</Tag></div>
    {typeof value.amount_minor === "number" && <p className="r-amount">{amount(value.amount_minor, String(readback.currency ?? value.currency ?? "USD"))}</p>}
    <p className="t-muted">{known}</p>
    <Facts value={{ record_number: value.provider_object_id, system, place, approved: value.approval_id ? "By a person, before it was sent" : null,
      can_be_undone: value.irreversible ? "No" : null, warnings: value.warnings, attempts: Number(value.attempts) > 1 ? value.attempts : null }} />
    {link}<StoredRecord value={value} />
  </article>;
}

const minutes = (value: unknown) => {
  const total = Math.round(Number(value));
  return total >= 60 ? `${Math.floor(total / 60)} h ${total % 60} min` : `${total} min`;
};

/** Measured, estimated and unchecked figures never share a line, and a missing one says what it needs. */
export function Savings({ value }: { value: Row }) {
  const measured = (value.measured ?? {}) as Row, estimated = (value.estimated ?? {}) as Row, unchecked = (value.unverified ?? {}) as Row;
  const costs = Object.entries((measured.usage_costs_usd_by_basis ?? {}) as Record<string, string>);
  const total = costs.reduce((sum, [, cost]) => sum + Number(cost), 0);
  const missing = Array.isArray(value.missing_evidence) ? value.missing_evidence as string[] : [];
  const ideas = Array.isArray(unchecked.opportunities) ? unchecked.opportunities as Row[] : [];
  return <div className="r-savings">
    <section aria-label="Measured"><h3>Measured</h3>
      <dl className="r-facts"><div><dt>Time saved</dt><dd>{measured.time_saved_minutes == null ? "Not measured yet" : minutes(measured.time_saved_minutes)}</dd></div>
        <div><dt>Cost of running it</dt><dd>{dollars(total)}</dd></div></dl>
      {costs.length > 1 && <Facts value={Object.fromEntries(costs.map(([basis, cost]) => [`${basis}_usd`, cost]))} />}</section>
    <section aria-label="Estimated"><h3>Estimated</h3>
      <dl className="r-facts"><div><dt>Time saved</dt><dd>{estimated.time_saved_minutes == null ? "No estimate yet" : minutes(estimated.time_saved_minutes)}</dd></div>
        <div><dt>Money saved</dt><dd>{estimated.financial_savings_usd == null ? "No estimate yet" : dollars(estimated.financial_savings_usd)}</dd></div>
        {estimated.roi_percent != null && <div><dt>Return on its cost</dt><dd>{Number(estimated.roi_percent)}%</dd></div>}</dl>
      {Number(estimated.denominator) > 0 && <p className="t-muted">From {String(estimated.denominator)} correct trial {Number(estimated.denominator) === 1 ? "case" : "cases"} and the minutes you gave for doing it by hand.</p>}</section>
    {ideas.length > 0 && <section aria-label="Not checked"><h3>Not checked</h3><p className="t-muted">{String(unchecked.note ?? "")}</p>
      <ul className="r-list">{ideas.map((idea, at) => <li key={at}>{words(String(idea.metric))}: {String(idea.value)} {String(idea.unit)}</li>)}</ul></section>}
    {missing.length > 0 && <section aria-label="What is missing"><h3>To show more here</h3><ul className="r-list">{missing.map(item => <li key={item}>{item}</li>)}</ul></section>}
    <StoredRecord value={value} />
  </div>;
}

export type ExpectedCase = { reference: string; field: string; value: string };
const FIELDS: [string, string][] = [["outcome", "Final result"], ["would_escalate", "Asks a person"], ["order_summary", "Order summary"]];

/** The server compares stored values exactly, so "yes" and numbers are sent as what they are. */
export function expectedOutcomes(cases: ExpectedCase[]): Row {
  const result: Record<string, Row> = {};
  for (const { reference, field, value } of cases) {
    const id = reference.trim(), name = field.trim(), text = value.trim();
    if (!id && !text) continue;
    if (!id || !name || !text) throw new Error("Give every expected case a name, a field and the value you expect.");
    const parsed = /^(yes|true)$/i.test(text) ? true : /^(no|false)$/i.test(text) ? false : /^-?\d+(\.\d+)?$/.test(text) ? Number(text) : text;
    result[id] = { ...result[id], [name]: parsed };
  }
  return result;
}

export function ExpectedCases({ cases, onChange }: { cases: ExpectedCase[]; onChange: (cases: ExpectedCase[]) => void }) {
  const [other, setOther] = useState<Set<number>>(new Set());
  const edit = (at: number, change: Partial<ExpectedCase>) => onChange(cases.map((item, index) => index === at ? { ...item, ...change } : item));
  return <fieldset className="r-cases"><legend>What should happen</legend>
    <p className="t-muted">Name each test input and the result you expect. Use the same name under Try an input.</p>
    {cases.map((item, at) => <div className="r-case" key={at} role="group" aria-label={`Expected case ${at + 1}`}>
      <label>Case name<input value={item.reference} maxLength={200} placeholder="Order from Harbor Bistro" onChange={event => edit(at, { reference: event.target.value })} /></label>
      <label>Check<select value={other.has(at) ? "" : item.field} onChange={event => {
        const next = new Set(other); if (event.target.value) next.delete(at); else next.add(at); setOther(next);
        edit(at, { field: event.target.value });
      }}>{FIELDS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}<option value="">Another field</option></select></label>
      {other.has(at) && <label>Field name<input value={item.field} maxLength={100} placeholder="total" onChange={event => edit(at, { field: event.target.value })} /></label>}
      <label>Should be<input value={item.value} maxLength={2000} placeholder={item.field === "would_escalate" ? "Yes or no" : "completed"} onChange={event => edit(at, { value: event.target.value })} /></label>
      <button type="button" className="button secondary" aria-label={`Remove expected case ${at + 1}`} onClick={() => { setOther(new Set()); onChange(cases.filter((_, index) => index !== at)); }}>Remove</button>
    </div>)}
    <button type="button" className="button secondary" onClick={() => onChange([...cases, { reference: "", field: "outcome", value: "" }])}>Add an expected case</button>
  </fieldset>;
}
