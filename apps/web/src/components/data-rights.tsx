"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError, Row } from "@/lib/api";
import { Heading, human, Section } from "./business-ui";
import { Brand } from "./icon";
import { Outcome, useChange } from "./second-factor";

type Manifest = { datasets: { name: string }[]; not_included: { name: string; reason: string }[]; limitations: string[] };
type Page = { records: unknown[]; next_cursor?: string | null };
type Closing = {
  completed_now: Row; needs_manual_action: { provider: string; action: string }[]; retained: { table: string; reason: string }[]; not_done: string[];
};

const LABELS: Record<string, string> = {
  vault_secrets: "Provider passwords and keys", oauth_tokens: "Assistant sign-in tokens", oauth_authorization_requests: "Assistant sign-ins in progress",
  connection_sessions: "Provider sign-ins in progress", shopify_installs: "Store installations", provider_event_subscriptions: "Provider delivery settings",
  webhook_inbox: "Incoming provider deliveries", jobs: "Work queue", outbox: "Event queue", api_idempotency: "Repeat-request protection",
  budget_holds: "Budget held for running tasks", audit_events: "Activity history", run_events: "Task history", usage_events: "Usage",
  action_receipts: "Receipts", action_authorizations: "Permission checks", automation_policies: "Permissions you signed", memberships: "Team roles",
};
const label = (name: string) => LABELS[name] ?? human(name);

function save(name: string, content: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(content, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url; link.download = name; link.click();
  URL.revokeObjectURL(url);
}

/** Every page is checked against the business on screen, so switching in another tab cannot mix two businesses. */
async function collect(dataset: string, organizationId: string) {
  const records: unknown[] = [];
  let cursor: string | undefined;
  do {
    const page = await api<Page>(`/v1/data-export/${encodeURIComponent(dataset)}`, {
      method: "POST", body: { limit: 1000, cursor }, expectedOrganization: organizationId });
    records.push(...page.records);
    cursor = page.next_cursor ?? undefined;
  } while (cursor);
  return records;
}

function Closed({ report, onContinue }: { report: Closing; onContinue: () => void }) {
  return <Section title="This business is closed">
    <p className="t-done" role="status">Everything has stopped, and nobody can open this business any more.</p>
    {report.needs_manual_action.length > 0 && <><h3 className="t-subhead">For you to do</h3>
      <ul className="t-list">{report.needs_manual_action.map((item, at) => <li key={at}><div className="t-person"><div><strong>{human(item.provider)}</strong><span>{item.action}</span></div></div></li>)}</ul></>}
    <h3 className="t-subhead">What happens next</h3>
    {report.not_done.map(line => <p className="t-muted" key={line}>{line}</p>)}
    <details className="t-more"><summary>What is kept, and why</summary>
      <ul className="t-list">{report.retained.map(item => <li key={item.table}><div className="t-person"><div><strong>{label(item.table)}</strong><span>{item.reason}</span></div></div></li>)}</ul></details>
    <button type="button" className="button primary" onClick={onContinue}>Continue</button>
  </Section>;
}

/** Where Meta sends someone who removed Gluons from their Facebook account. It needs no sign-in and names nobody. */
export function DataDeletionStatus({ code }: { code: string }) {
  const [request, setRequest] = useState<{ received_at: string } | null>(null);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    api<{ received_at: string }>(`/v1/data-deletion/${encodeURIComponent(code)}`).then(setRequest)
      .catch(error => setProblem(error instanceof ApiError && error.status === 404 ? "We have no request with this code. Check the link that Facebook showed you." : (error as Error).message));
  }, [code]);
  return <main className="onboarding-page"><Brand /><div className="onboarding-card t-page">
    <h1>Your data deletion request</h1>
    {problem ? <p role="alert">{problem}</p> : !request ? <p role="status">Loading…</p> : <>
      <p className="t-done" role="status">Done. Gluons keeps nothing under your Facebook account.</p>
      <p>Your request arrived on {new Date(request.received_at).toLocaleDateString(undefined, { dateStyle: "long" })}. Gluons doesn&apos;t save your Facebook ID, name or profile, so there was nothing to delete.</p>
      <p>A WhatsApp number that a business connected belongs to that business. Its owner can remove it in Gluons, under Connections, or close the whole business under Your data.</p>
      <p className="t-muted">Confirmation code: <code>{code}</code></p></>}
  </div></main>;
}

export function DataRights({ can, organization, organizationId, onClosed }: {
  can: (permission: string) => boolean; organization: string; organizationId: string; onClosed: () => Promise<void>;
}) {
  const [manifest, setManifest] = useState<Manifest | null>(null);
  const [progress, setProgress] = useState("");
  const [report, setReport] = useState<Closing | null>(null);
  const download = useChange(), closing = useChange();
  const allowed = can("data:export");
  const { setError } = download;
  const load = useCallback(async () => {
    if (!allowed) return;
    try { setManifest(await api<Manifest>("/v1/data-export", { expectedOrganization: organizationId })); }
    catch (err) { setError((err as Error).message); }
  }, [allowed, organizationId, setError]);
  useEffect(() => { void load(); }, [load]);

  const one = (dataset: string) => download.run(async () => {
    const records = await collect(dataset, organizationId);
    save(`gluons-${dataset}.json`, records);
    return records.length;
  }, `Saved ${human(dataset)}.`);

  const everything = () => download.run(async () => {
    const datasets: Record<string, unknown[]> = {};
    try {
      for (const [at, { name }] of manifest!.datasets.entries()) {
        setProgress(`Collecting ${human(name)} (${at + 1} of ${manifest!.datasets.length})`);
        datasets[name] = await collect(name, organizationId);
      }
    } finally { setProgress(""); }
    save("gluons-business.json", { format: "gluons.business-export.v1", business: organization, exported_at: new Date().toISOString(),
      not_included: manifest!.not_included, limitations: manifest!.limitations, datasets });
  }, "Saved in one file.");

  async function close(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    await closing.run(async () => setReport(await api<Closing>("/v1/organizations/current/delete-request", {
      method: "POST", expectedOrganization: organizationId,
      body: { confirm_name: fields.get("confirm_name"), export_acknowledged: fields.get("export_acknowledged") === "on" } })));
  }

  return <div className="t-page">
    <Heading eyebrow="OWNER ONLY" title="Your data" description="Download what this business holds, or close it." />
    {report ? <Closed report={report} onContinue={() => void onClosed()} /> : <>
      {!allowed && <Section title="Owner access required"><p className="t-muted">Only a business owner can export or delete business data, and only here in Gluons Web.</p></Section>}
      {allowed && <Section title="Download">
        <Outcome change={download} />
        <p className="t-muted">One file with this business’s records. The text of messages, documents and order lines is not in it, so copy anything you need from those first. Provider passwords and keys are never included.</p>
        <button type="button" className="button primary" disabled={download.busy || !manifest} onClick={() => void everything()}>Download everything</button>
        {progress && <p className="t-muted" role="status" aria-live="off">{progress}</p>}
        {manifest && <><details className="t-more"><summary>Download one kind of record</summary>
          <div className="t-chips">{manifest.datasets.map(({ name }) => <button type="button" className="button secondary" key={name} disabled={download.busy} onClick={() => void one(name)}>{human(name)}</button>)}</div></details>
        <details className="t-more"><summary>What is not included, and why</summary>
          <ul className="t-list">{manifest.not_included.map(item => <li key={item.name}><div className="t-person"><div><strong>{label(item.name)}</strong><span>{item.reason}</span></div></div></li>)}</ul></details></>}
      </Section>}
      {can("org:delete") && <Section title="Close this business">
        <Outcome change={closing} />
        <p className="t-muted">Every automation stops and every connected account is disconnected straight away. Business records are erased after the waiting period. Signed history is kept, and the result lists exactly what stays. This cannot be undone.</p>
        <form className="t-form" onSubmit={close}>
          <label className="grow">Type {organization} to confirm<input name="confirm_name" required autoComplete="off" /></label>
          <label className="checkbox-label"><input type="checkbox" name="export_acknowledged" required /> I have downloaded what I need</label>
          <button className="button danger-outline" disabled={closing.busy}>{closing.busy ? "Closing…" : "Close this business"}</button>
        </form>
      </Section>}
    </>}
  </div>;
}

/** The person's own account: separate from any business, so it also works for someone who belongs to none. */
export function YourAccount({ email }: { email: string }) {
  const [state, setState] = useState<{ businesses: number; only_owner_of: { id: string; name: string }[] } | null>(null);
  const [asking, setAsking] = useState(false);
  const change = useChange();

  async function begin() {
    await change.run(async () => { setState(await api("/v1/auth/account")); setAsking(true); });
  }
  async function close(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const confirm = new FormData(event.currentTarget).get("confirm_email");
    if (await change.run(() => api("/v1/auth/account/close", { method: "POST", body: { confirm_email: confirm } }))) {
      // A full load, so nothing about the closed account stays on the page.
      window.location.assign("/login?account=closed");
    }
  }

  const blocked = state?.only_owner_of ?? [];
  return <Section title="Your account">
    <Outcome change={change} />
    <div className="t-row"><div><strong>A copy of your details</strong><span>Your profile, ways to sign in, sessions and the businesses you belong to.</span></div>
      <button type="button" className="button secondary" disabled={change.busy} onClick={() => void change.run(async () => save("gluons-account.json", await api("/v1/auth/account/export", { method: "POST" })), "Saved your account details.")}>Download my details</button></div>
    {!asking && <div className="t-row"><div><strong>Close your account</strong><span>Erases your details and signs you out everywhere.</span></div>
      <button type="button" className="button danger-outline" disabled={change.busy} onClick={() => void begin()}>Close my account</button></div>}
    {asking && blocked.length > 0 && <div className="t-warning" role="alert">
      <p>You are the only owner of <strong>{blocked.map(item => item.name).join(", ")}</strong>. Invite another owner under Team, or close the business under Your data, then come back.</p>
      <button type="button" className="button secondary" onClick={() => setAsking(false)}>Keep my account</button></div>}
    {asking && blocked.length === 0 && <form className="t-form" onSubmit={close}>
      <p className="t-muted">Your name, address, passkey and linked accounts are erased, and your assistants are disconnected.{state!.businesses > 0 && ` You leave ${state!.businesses === 1 ? "1 business" : `${state!.businesses} businesses`}.`} Each business keeps the signed record of what you approved, without your name. This cannot be undone.</p>
      <label className="grow">Type {email} to confirm<input name="confirm_email" type="email" required autoComplete="off" /></label>
      <div className="t-confirm"><button className="button danger-outline" disabled={change.busy}>{change.busy ? "Closing…" : "Close my account"}</button>
        <button type="button" className="button secondary" disabled={change.busy} onClick={() => setAsking(false)}>Keep my account</button></div>
    </form>}
  </Section>;
}
