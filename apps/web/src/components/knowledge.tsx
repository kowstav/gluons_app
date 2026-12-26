"use client";

import { FormEvent, useState } from "react";
import { api } from "@/lib/api";
import { Alert, Heading, Section, Tag, useOwnerResource, Waiting } from "./business-ui";
import { Outcome, useChange } from "./second-factor";

type Note = { id: string; title: string; body: string; source: string | null; version: number; audience: string[]; created_at: string; updated_at: string };
type Change = { what: "created" | "changed" | "removed"; version: number; at: string; by: string };

const day = (value: string) => new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

function NoteForm({ note, mayPublish, busy, onSave, onCancel }: {
  note?: Note; mayPublish: boolean; busy: boolean; onCancel?: () => void;
  onSave: (fields: { title: string; body: string; source: string | null; voice: boolean }) => Promise<boolean>;
}) {
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget, fields = new FormData(form);
    if (await onSave({ title: String(fields.get("title")), body: String(fields.get("body")), source: String(fields.get("source") || "") || null, voice: fields.get("voice") === "on" })) form.reset();
  }
  return <form onSubmit={event => void submit(event)}>
    <label>Title<input name="title" required maxLength={300} defaultValue={note?.title} placeholder="Business hours and service area" /></label>
    <label>What should Gluons know?<textarea name="body" rows={8} required maxLength={100000} defaultValue={note?.body} placeholder="Facts your automations may use" /></label>
    <label>Where it comes from (optional)<input name="source" maxLength={2000} defaultValue={note?.source ?? ""} placeholder="Price list, March 2026" /></label>
    {!note && mayPublish && <label className="checkbox-label"><input type="checkbox" name="voice" /><span>Callers may hear this on the phone</span></label>}
    <div className="button-row"><button className="button primary" disabled={busy}>{note ? "Save the change" : "Add it"}</button>
      {onCancel && <button type="button" className="button secondary" onClick={onCancel}>Keep it as it was</button>}</div>
  </form>;
}

function NoteRow({ note, organizationId, mayWrite, mayPublish, onChanged }: { note: Note; organizationId: string; mayWrite: boolean; mayPublish: boolean; onChanged: () => Promise<void> }) {
  const change = useChange();
  const [mode, setMode] = useState<"read" | "edit" | "remove">("read");
  const [history, setHistory] = useState<Change[] | null>(null);
  const heard = note.audience.includes("voice"), mayChange = mayWrite && (!heard || mayPublish);
  const path = `/v1/knowledge/documents/${encodeURIComponent(note.id)}`;
  const send = (work: () => Promise<unknown>) => change.run(async () => { await work(); setMode("read"); setHistory(null); await onChanged(); });
  return <details className="knowledge-item t-page">
    <summary><strong>{note.title}</strong>{heard ? <Tag tone="amber">Callers may hear this</Tag> : <Tag>Only your automations</Tag>}</summary>
    <Outcome change={change} />
    {mode === "edit" ? <NoteForm note={note} mayPublish={mayPublish} busy={change.busy} onCancel={() => setMode("read")}
      onSave={fields => send(() => api(path, { method: "PUT", expectedOrganization: organizationId, body: { title: fields.title, body: fields.body, source: fields.source, expected_version: note.version } }))} />
      : <><p className="k-body">{note.body}</p>
        <p className="t-muted">{note.source ? `From ${note.source}. ` : "No source given. "}Version {note.version}, {note.version > 1 ? "changed" : "added"} {day(note.updated_at)}.</p>
        {mode === "remove" ? <div role="group" aria-label={`Remove ${note.title}`}><p>Remove this? The text is deleted. Work already done with it stays as it is.</p><div className="button-row">
          <button type="button" className="button danger-outline" disabled={change.busy} onClick={() => void send(() => api(`${path}?expected_version=${note.version}`, { method: "DELETE", expectedOrganization: organizationId }))}>Remove it</button>
          <button type="button" className="button secondary" onClick={() => setMode("read")}>Keep it</button></div></div>
          : <div className="button-row">{mayChange && <><button type="button" className="button secondary compact" onClick={() => setMode("edit")}>Correct</button>
            <button type="button" className="button secondary compact" onClick={() => setMode("remove")}>Remove</button></>}
            <button type="button" className="text-button" disabled={change.busy} onClick={() => void change.run(async () => setHistory((await api<{ history: Change[] }>(`${path}/history`, { expectedOrganization: organizationId })).history))}>Who changed it</button></div>}
        {history && <ul className="t-list">{history.map(item => <li key={item.version}>Version {item.version} {item.what === "created" ? "added" : item.what} by {item.by}, {day(item.at)}</li>)}</ul>}</>}
  </details>;
}

export function Knowledge({ can, organizationId }: { can: (permission: string) => boolean; organizationId: string }) {
  const { data, error, loading, load } = useOwnerResource<{ documents: Note[] }>("/v1/knowledge/documents", organizationId);
  const change = useChange();
  const mayWrite = can("knowledge:write"), mayPublish = can("policies:sign");
  return <><Heading eyebrow="YOUR WORKSPACE" title="What Gluons knows" description="Facts about your business that your automations may use. They never change what Gluons is allowed to do." />
    <div className="detail-grid"><Section title="Your notes"><Alert error={error} retry={() => void load()} />
      {loading && !data ? <Waiting /> : data?.documents.length ? data.documents.map(note => <NoteRow key={`${note.id}:${note.version}`} note={note} organizationId={organizationId} mayWrite={mayWrite} mayPublish={mayPublish} onChanged={load} />)
        : !error && <p className="t-muted">Nothing here yet. Opening hours, delivery days and return rules are a good start.</p>}</Section>
      {mayWrite && <Section title="Add a note"><Outcome change={change} /><NoteForm mayPublish={mayPublish} busy={change.busy} onSave={fields => change.run(async () => {
        await api("/v1/knowledge/documents", { method: "POST", expectedOrganization: organizationId, body: { title: fields.title, body: fields.body, source: fields.source, kind: "note", audience: fields.voice ? ["voice"] : [] } });
        await load();
      }, "Added.")} /></Section>}</div></>;
}
