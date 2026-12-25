"use client";

import { FormEvent, ReactNode, useState } from "react";
import { api } from "@/lib/api";
import { Alert, useOwnerResource, Waiting } from "./business-ui";
import "@/app/recovery.css";

type Line = { raw: string; quantity: number; unit: string | null; item_text: string; sku: string | null; name: string | null; problems: string[]; candidates: string[] };
type Order = {
  message: string; subject: string | null; customer: string | null; delivery_date: string | null; reasons: string[]; duplicate: boolean;
  lines: Line[]; items: { sku: string; name: string; unit: string }[];
};
type Draft = { key: number; raw: string; item: string; quantity: string };

const PROBLEMS: Record<string, string> = {
  ambiguous_sku: "More than one product fits.", unknown_item: "No product fits.", invalid_unit: "This product isn't sold in that unit.",
  invalid_quantity: "The quantity isn't a whole number.", unavailable: "There isn't enough in stock.", repeated_item: "This product is already on another line.",
};

/** Settles an order Gluons would not guess at. Falls back to the plain decision when the review isn't about an order. */
export function OrderReview({ approval, organizationId, canDecide, onDone, fallback }: {
  approval: { id: string; version: number }; organizationId: string; canDecide: boolean; onDone: () => Promise<void> | void; fallback: ReactNode;
}) {
  const { data, error, loading } = useOwnerResource<Order>(canDecide ? `/v1/approvals/${approval.id}/order` : null, organizationId);
  if (loading && !data) return <Waiting label="Loading the order…" />;
  if (!data) return <>{error && error !== "Order under review not found." && <Alert error={error} />}{fallback}</>;
  return <ReviewForm order={data} approval={approval} organizationId={organizationId} onDone={onDone} />;
}

function ReviewForm({ order, approval, organizationId, onDone }: {
  order: Order; approval: { id: string; version: number }; organizationId: string; onDone: () => Promise<void> | void;
}) {
  const [lines, setLines] = useState<Draft[]>(() => order.lines.map((line, key) => ({
    key, raw: line.raw, item: line.sku ?? "", quantity: Number.isInteger(line.quantity) && line.quantity > 0 ? String(line.quantity) : "" })));
  const [day, setDay] = useState(order.delivery_date ?? "");
  const [changed, setChanged] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const readCleanly = order.lines.length > 0 && order.lines.every(line => line.sku && !line.problems.length);
  const id = approval.id;

  function edit(key: number, value: Partial<Draft>) {
    setChanged(true);
    setLines(rows => rows.map(row => row.key === key ? { ...row, ...value } : row));
  }

  async function decide(decision: "approve" | "deny", resolution?: object) {
    setBusy(true);
    setFailure(null);
    try {
      await api(`/v1/approvals/${id}/decide`, { method: "POST", expectedOrganization: organizationId,
        body: { decision, expected_version: approval.version, reason: null, ...(resolution ? { resolution } : {}) } });
      await onDone();
    } catch (err) {
      setFailure((err as Error).message);
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const delivery = day && day !== order.delivery_date ? { delivery_date: day } : {};
    if (readCleanly && !changed) return void decide("approve", delivery);
    void decide("approve", { ...delivery, lines: lines.map(line => ({
      raw: line.raw || line.item, item_text: line.item, quantity: Number(line.quantity),
      unit: order.items.find(item => item.sku === line.item)?.unit })) });
  }

  return <form className="order-review" onSubmit={submit}>
    <section aria-labelledby={`${id}-message`}>
      <h3 id={`${id}-message`}>What the customer wrote</h3>
      {order.customer && <p className="small-print">From {order.customer}{order.subject ? `, “${order.subject}”` : ""}</p>}
      <blockquote>{order.message || "The message has no text."}</blockquote>
    </section>
    {order.duplicate ? <p className="callout">This matches an order you already have. Stop it here, or enter it by hand if the customer wants it twice.</p> : <>
      <fieldset disabled={busy}>
        <legend>What goes on the order</legend>
        {lines.map((line, index) => {
          const source = order.lines.find((_, at) => at === line.key);
          return <div className="order-line" key={line.key}>
            <p>{line.raw ? <q>{line.raw}</q> : "Added by you"}{source?.problems.map(problem => <small key={problem}>{PROBLEMS[problem] ?? "Check this line."}</small>)}</p>
            <label>Product for line {index + 1}
              <select required value={line.item} onChange={event => edit(line.key, { item: event.target.value })}>
                <option value="">Choose a product</option>
                {sorted(order, source).map(item => <option key={item.sku} value={item.sku}>{item.name}, {item.unit} ({item.sku})</option>)}
              </select>
            </label>
            <label>Quantity for line {index + 1}
              <input type="number" inputMode="numeric" min={1} max={1000000} step={1} required value={line.quantity}
                onChange={event => edit(line.key, { quantity: event.target.value })} />
            </label>
            <button type="button" className="text-button" aria-label={`Remove line ${index + 1}`}
              onClick={() => { setChanged(true); setLines(rows => rows.filter(row => row.key !== line.key)); }}>Remove</button>
          </div>;
        })}
        <button type="button" className="text-button" onClick={() => { setChanged(true);
          setLines(rows => [...rows, { key: Math.max(order.lines.length, ...rows.map(row => row.key)) + 1, raw: "", item: "", quantity: "" }]); }}>Add a line</button>
        <label>Delivery day
          <input type="date" value={day} onChange={event => setDay(event.target.value)} />
          <small>Leave it empty if the customer gave none. You see the day again before anything is written.</small>
        </label>
      </fieldset>
      <p className="small-print">Gluons checks this again, then asks you to approve the finished order. Nothing is written yet.</p>
    </>}
    <Alert error={failure} />
    <div className="button-row">
      <button type="button" className="button secondary" disabled={busy} onClick={() => void decide("deny")}>Stop this order</button>
      {!order.duplicate && <button type="submit" className="button primary" disabled={busy || !lines.length}>
        {readCleanly && !changed ? "It was read correctly" : "Use these corrections"}</button>}
    </div>
  </form>;
}

/** The products that could fit come first. The rest stay in name order. */
function sorted(order: Order, line?: Line) {
  const likely = new Set(line?.candidates ?? []);
  return [...order.items].sort((a, b) => Number(likely.has(b.sku)) - Number(likely.has(a.sku)));
}
