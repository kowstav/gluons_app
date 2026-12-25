"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";
import { Alert, human, Section, Tag, useOwnerResource } from "./business-ui";
import "@/app/recovery.css";

type Unsettled = {
  receipt_id: string; title: string; status: string; provider: string | null; account: string | null; environment: string;
  approved: Record<string, unknown>; provider_object_id: string | null; differences: unknown[]; run_id: string | null; automation: string | null;
  since: string; last_check: { result?: string; at?: string } | null; explanation: string;
};

const CHECKED: Record<string, string> = {
  matches: "Found, and it matches what you approved. The work continues.",
  differs: "Found, but it differs from what you approved. Correct it there, then check again.",
  not_found: "No matching record was found. You can send it again in the next 15 minutes.",
  account_needs_reconnecting: "The account needs reconnecting before Gluons can look. Open Connections first.",
};

/** Writes that never got a clear answer. Checking never writes, and sending again waits for a check that found nothing. */
export function UnsettledActions({ organizationId, canControl }: { organizationId: string; canControl: boolean }) {
  const { data, error, load } = useOwnerResource<{ actions: Unsettled[] }>("/v1/actions/unresolved", organizationId);
  const [notice, setNotice] = useState("");
  const rows = data?.actions ?? [];
  if (!rows.length && !error && !notice) return null;
  return <Section title="Writes to check" meta={<span className="small-print">{rows.length} open</span>}>
    <Alert error={error} retry={load} />
    {notice && <p className="success-box" role="status">{notice}</p>}
    {rows.map(row => <Action key={row.receipt_id} row={row} organizationId={organizationId} canControl={canControl}
      onSettled={async message => { setNotice(message); await load(); }} />)}
  </Section>;
}

function Action({ row, organizationId, canControl, onSettled }: {
  row: Unsettled; organizationId: string; canControl: boolean; onSettled: (message: string) => Promise<void>;
}) {
  const [result, setResult] = useState<string | null>(null);
  const [settling, setSettling] = useState<"send-again" | "close" | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  async function act(path: string, body?: object): Promise<Record<string, unknown> | null> {
    setBusy(true);
    setFailure(null);
    try {
      return await api(`/v1/actions/${row.receipt_id}/${path}`, { method: "POST", body, expectedOrganization: organizationId });
    } catch (err) {
      setFailure((err as Error).message);
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function check() {
    const answer = await act("check");
    if (!answer) return;
    const found = String(answer.result);
    if (found === "matches") return onSettled(CHECKED.matches);
    setResult(found);
  }

  async function settle() {
    const sending = settling === "send-again";
    if (await act(settling!, { note })) await onSettled(sending ? "Sending it again. It shows here if there is still no clear answer." : "Closed. Your note is in the audit history.");
  }

  return <article className="unsettled-action">
    <div className="inline-between"><h3>{row.title}</h3><Tag tone="amber">{row.status === "mismatch" ? "Doesn't match" : "No clear answer"}</Tag></div>
    <p>{row.explanation}</p>
    <p className="small-print">{[row.automation, row.account || human(row.provider), row.environment !== "live" && `${human(row.environment)} account`,
      new Date(row.since).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })].filter(Boolean).join(" · ")}</p>
    {row.differences.length > 0 && <ul>{row.differences.map((item, index) => <li key={index}>{typeof item === "string" ? item : JSON.stringify(item)}</li>)}</ul>}
    <details><summary>What you approved</summary><pre className="json-view">{JSON.stringify(row.approved, null, 2)}</pre></details>
    {result && <p className="callout" role="status">{CHECKED[result] ?? "Gluons couldn't look it up right now. Nothing changed."}</p>}
    <Alert error={failure} />
    {settling ? <form className="settle-form" onSubmit={event => { event.preventDefault(); void settle(); }}>
      <label>{settling === "close" ? "What did you find in your account?" : "Why is it safe to send again?"}
        <input required minLength={3} maxLength={1000} value={note} onChange={event => setNote(event.target.value)} />
      </label>
      <div className="button-row"><button type="button" className="button secondary" onClick={() => setSettling(null)}>Back</button>
        <button className="button primary" disabled={busy}>{settling === "close" ? "Close it" : "Send it again"}</button></div>
    </form> : <div className="button-row">
      {row.run_id && <Link className="button secondary compact" href={`/runs/${row.run_id}`}>See the task</Link>}
      {canControl && <button type="button" className="button secondary compact" disabled={busy} onClick={() => setSettling("close")}>Close with a note</button>}
      {canControl && result === "not_found" && <button type="button" className="button secondary compact" disabled={busy} onClick={() => setSettling("send-again")}>Send again</button>}
      {canControl && <button type="button" className="button primary compact" disabled={busy} onClick={() => void check()}>{busy ? "Checking…" : "Check now"}</button>}
    </div>}
  </article>;
}

const RETRYABLE = new Set(["run.advance", "gmail.sync", "gmail.ingest", "whatsapp.process", "automation.finalize_cancel"]);

export function RetryJob({ incident, organizationId, onDone, onError }: {
  incident: Record<string, unknown>; organizationId: string; onDone: () => Promise<void> | void; onError: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const diagnosis = (incident.diagnosis ?? {}) as Record<string, unknown>;
  if (incident.kind !== "dead_letter" || diagnosis.retried_at || !RETRYABLE.has(String(diagnosis.kind))) return null;
  return <button type="button" className="button secondary compact" disabled={busy} onClick={async () => {
    setBusy(true);
    try { await api(`/v1/incidents/${encodeURIComponent(String(incident.id))}/retry`, { method: "POST", expectedOrganization: organizationId }); await onDone(); }
    catch (err) { onError((err as Error).message); }
    finally { setBusy(false); }
  }}>Run it again</button>;
}
