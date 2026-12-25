"use client";

import Link from "next/link";
import { FormEvent, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { Alert, Heading, human, Section, Tag, useOwnerResource, Waiting } from "./business-ui";
import "@/app/recovery.css";

type Minutes = { events: number; median: number; p95: number; longest: number } | null;
type Event = { id: string; at: string; outcome: string; verdict: string | null; message?: string; result?: string | null; record?: string | null };
type Report = {
  evidence: string; events: number; days_with_events: number; outcomes: Record<string, number>;
  judged: { count: number; of: number }; correct: { count: number; of: number; share: string | null };
  receipts: { confirmed_by_readback: number; of: number }; safety: Record<string, number>;
  minutes_to_first_question: Minutes; minutes_to_confirmed_record: Minutes; minutes_people_took_to_decide: Minutes;
  support_minutes: { recorded: number; entries: number }; costs_usd_by_basis: Record<string, string>;
  gate: { passed: boolean; misses: string[] }; recent_events: Event[];
};

const OUTCOMES: Record<string, string> = {
  autonomous: "Written without asking", approved: "Written after your approval", corrected: "Written after your correction", exception: "Handed to a person",
  duplicate: "Stopped as a repeat", unreadable: "Held because of an attachment", failed: "Failed", unresolved: "No clear answer", waiting: "Still waiting",
};
const PERIODS = [["7", "Last 7 days"], ["14", "Last 14 days"], ["30", "Last 30 days"]] as const;
const spent = (value: Minutes) => value ? `${value.median} min` : "Not measured";

export function PilotReport({ automationId, organizationId, canJudge }: { automationId: string; organizationId: string; canJudge: boolean }) {
  const [days, setDays] = useState("14");
  const path = useMemo(() => {
    const since = new Date(Date.now() - Number(days) * 86400000).toISOString();
    return `/v1/reports/pilot?automation_id=${encodeURIComponent(automationId)}&since=${encodeURIComponent(since)}`;
  }, [automationId, days]);
  const { data, error, load } = useOwnerResource<Report>(path, organizationId);
  return <>
    <Link className="back-link" href={`/automations/${automationId}`}>← Back to automation</Link>
    <Heading eyebrow="PILOT" title="How the pilot is going" description="Counted from what actually happened. Only a person can say whether it was right."
      action={<label className="period-picker">Period<select value={days} onChange={event => setDays(event.target.value)}>{PERIODS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>} />
    <Alert error={error} retry={load} />
    {!data ? !error && <Waiting label="Counting…" /> : <>
      {data.evidence !== "live" && <p className="callout">{data.evidence === "none" ? "Nothing has been written to an outside account in this period." :
        "These records come from simulated or sandbox accounts. They rehearse the pilot and can't pass it."}</p>}
      <div className="pilot-stats">
        <Stat label="Events" value={String(data.events)} note={`over ${data.days_with_events} ${data.days_with_events === 1 ? "day" : "days"}`} />
        <Stat label="Judged correct" value={`${data.correct.count} of ${data.correct.of}`} note={`${data.judged.count} judged so far`} />
        <Stat label="Records confirmed" value={`${data.receipts.confirmed_by_readback} of ${data.receipts.of}`} note="read back from the account" />
        <Stat label="Your decision time" value={spent(data.minutes_people_took_to_decide)} note="half were faster" />
        <Stat label="Message to confirmed record" value={spent(data.minutes_to_confirmed_record)} note="half were faster" />
        <Stat label="Support time" value={`${data.support_minutes.recorded} min`} note={`${data.support_minutes.entries} entries`} />
      </div>
      <Section title="What happened to each event">
        <ul className="outcome-list">{Object.entries(data.outcomes).filter(([, count]) => count > 0).map(([name, count]) =>
          <li key={name}><span>{OUTCOMES[name] ?? human(name)}</span><strong>{count}</strong></li>)}</ul>
        {!data.events && <p>No events arrived in this period.</p>}
      </Section>
      <Section title="Ready to rely on it?" meta={<Tag tone={data.gate.passed ? "green" : "amber"}>{data.gate.passed ? "Passed" : "Not yet"}</Tag>}>
        {data.gate.passed ? <p>Every condition is met.</p> : <ul>{data.gate.misses.map(miss => <li key={miss}>{miss}</li>)}</ul>}
      </Section>
      <Section title="Was it right?">
        {data.recent_events.map(event => <EventRow key={event.id} event={event} organizationId={organizationId} canJudge={canJudge} onDone={load} />)}
      </Section>
      {canJudge && <SupportTime automationId={automationId} organizationId={organizationId} onDone={load} />}
    </>}
  </>;
}

function Stat({ label, value, note }: { label: string; value: string; note: string }) {
  return <div><span>{label}</span><strong>{value}</strong><small>{note}</small></div>;
}

function EventRow({ event, organizationId, canJudge, onDone }: { event: Event; organizationId: string; canJudge: boolean; onDone: () => Promise<void> }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  async function judge(submitted: FormEvent<HTMLFormElement>) {
    submitted.preventDefault();
    const verdict = ((submitted.nativeEvent as SubmitEvent).submitter as HTMLButtonElement).value;
    setBusy(true);
    setFailure(null);
    try {
      await api("/v1/reports/pilot/verdicts", { method: "POST", expectedOrganization: organizationId, body: { event_id: event.id, verdict, note } });
      setNote("");
      await onDone();
    } catch (err) { setFailure((err as Error).message); } finally { setBusy(false); }
  }
  return <details className="pilot-event">
    <summary><span>{new Date(event.at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</span><span>{OUTCOMES[event.outcome] ?? human(event.outcome)}</span>
      <Tag tone={event.verdict === "correct" ? "green" : event.verdict === "wrong" ? "red" : "neutral"}>{event.verdict ? human(event.verdict) : "Not judged"}</Tag></summary>
    {event.message !== undefined && <blockquote>{event.message || "The message has no text."}</blockquote>}
    {event.result && <p>{event.result}</p>}
    {event.record && <p className="small-print">Record {event.record}</p>}
    {canJudge && <form className="settle-form" onSubmit={judge}>
      <label>Why<input required minLength={3} maxLength={1000} value={note} onChange={change => setNote(change.target.value)} placeholder="Compared with the customer's message" /></label>
      <div className="button-row"><button className="button secondary compact" value="wrong" disabled={busy}>It was wrong</button><button className="button primary compact" value="correct" disabled={busy}>It was right</button></div>
    </form>}
    <Alert error={failure} />
  </details>;
}

function SupportTime({ automationId, organizationId, onDone }: { automationId: string; organizationId: string; onDone: () => Promise<void> }) {
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return <Section title="Time you spent helping it"><form className="settle-form" onSubmit={async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    setBusy(true);
    setFailure(null);
    try {
      await api("/v1/reports/pilot/support-time", { method: "POST", expectedOrganization: organizationId,
        body: { automation_id: automationId, minutes: Number(values.get("minutes")), note: values.get("note") } });
      form.reset();
      await onDone();
    } catch (err) { setFailure((err as Error).message); } finally { setBusy(false); }
  }}>
    <label>Minutes<input name="minutes" type="number" inputMode="numeric" min={1} max={1440} required /></label>
    <label>What you did<input name="note" required minLength={3} maxLength={1000} /></label>
    <Alert error={failure} />
    <div className="button-row"><button className="button primary compact" disabled={busy}>Add the time</button></div>
  </form></Section>;
}
