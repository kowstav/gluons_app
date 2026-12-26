"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError, Approval, Row } from "@/lib/api";
import { Alert, Heading, human, Section, Tag, Tone, Waiting } from "./business-ui";
import { actionName, amount, Change, dollars, Place, sentence, StoredRecord, when } from "./readable";
import { Outcome, useChange } from "./second-factor";
import { OrderReview } from "./order-review";

const TABS = ["pending", "approved", "denied", "expired"] as const;
const TONE: Record<string, Tone> = { pending: "amber", approved: "green", consumed: "green", denied: "red" };

function Card({ approval, organizationId, canDecide, chosen, onDecided }: {
  approval: Approval; organizationId: string; canDecide: boolean; chosen: boolean; onDecided: (words: string) => Promise<void>;
}) {
  const change = useChange();
  const after = (approval.records_after_preview ?? {}) as Row;
  const currency = typeof after.currency === "string" ? after.currency : "USD";
  async function decide(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const reason = new FormData(event.currentTarget).get("reason") || null;
    const button = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null;
    const decision = button?.value === "approve" ? "approve" : "deny";
    await change.run(async () => {
      try {
        // Named, so a decision made on an old screen can never land in the business opened in another tab.
        await api(`/v1/approvals/${approval.id}/decide`, { method: "POST", expectedOrganization: organizationId,
          body: { decision, reason, expected_version: approval.version } });
      } catch (err) {
        if (err instanceof ApiError && err.code === "ORG_CHANGED") throw new Error("You switched to another business in another tab. Nothing was decided. Reload to see that business’s requests.");
        throw err;
      }
      await onDecided(decision === "approve" ? `Approved: ${approval.title}` : `Denied: ${approval.title}. Nothing was sent.`);
    });
  }
  const form = <DecisionForm canDecide={canDecide} busy={change.busy} onSubmit={decide} />;
  return <Section title={approval.title} meta={<span><Place environment={approval.environment} /> <Tag tone={TONE[approval.status]}>{approval.status === "pending" ? "Needs you" : sentence(human(approval.status))}</Tag></span>}>
    <Outcome change={change} />
    {approval.amount_minor != null && <p className="r-amount">{amount(approval.amount_minor, currency)}</p>}
    <p className="r-summary">{approval.summary}</p>
    <p className="t-muted">{[approval.external_system, approval.status === "pending" ? `Expires ${when(approval.expires_at)}` : null,
      approval.required_approvals > 1 ? `${approval.required_approvals} people must approve` : null,
      approval.estimated_cost_usd ? `Costs about ${dollars(approval.estimated_cost_usd)} to run` : null,
      chosen ? "Opened from your notification" : null].filter(Boolean).join(" · ")}</p>
    <h3 className="t-subhead">{approval.records_before ? "What changes" : actionName(approval.action)}</h3>
    <Change before={approval.records_before} after={approval.records_after_preview} currency={currency} />
    <StoredRecord label="Exact record and where it came from" value={{ action: approval.action, before: approval.records_before, after: approval.records_after_preview,
      source_evidence: approval.source_evidence, risk_tier: approval.risk_tier, approval_id: approval.id }} />
    {approval.status === "pending" && approval.kind === "review" && <OrderReview approval={approval} organizationId={organizationId} canDecide={canDecide}
      onDone={() => onDecided(`Settled: ${approval.title}`)} fallback={form} />}
    {approval.status === "pending" && approval.kind !== "review" && form}
  </Section>;
}

function DecisionForm({ canDecide, busy, onSubmit }: { canDecide: boolean; busy: boolean; onSubmit: (event: FormEvent<HTMLFormElement>) => void }) {
  return <form className="r-decide" onSubmit={onSubmit}>
      <label>Note<input name="reason" placeholder="Optional, kept with your decision" maxLength={2000} /></label>
      <p className="t-muted">Nothing is sent until you approve, and only this exact record can be sent.</p>
      <div className="r-actions"><button name="decision" value="deny" className="button secondary" disabled={!canDecide || busy}>Deny</button>
        <button name="decision" value="approve" className="button primary" disabled={!canDecide || busy}>Approve</button></div>
      {!canDecide && <p className="t-muted">Your role can see this request but not decide it.</p>}
    </form>;
}

export default function Approvals({ can, focusId, organizationId }: { can: (permission: string) => boolean; focusId?: string; organizationId: string }) {
  const [status, setStatus] = useState<typeof TABS[number]>("pending");
  const [rows, setRows] = useState<Approval[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const load = useCallback(async () => {
    try {
      const listed = (await api<{ approvals: Approval[] }>(`/v1/approvals?status=${status}`, { expectedOrganization: organizationId })).approvals;
      const chosen = focusId && !listed.some(item => item.id === focusId)
        ? await api<Approval>(`/v1/approvals/${encodeURIComponent(focusId)}`, { expectedOrganization: organizationId }).catch(() => null) : null;
      setRows(chosen ? [chosen, ...listed] : listed); setError(null);
    } catch (err) { setError((err as Error).message); }
  }, [status, focusId, organizationId]);
  useEffect(() => { setRows(null); void load(); }, [load]);

  return <div className="t-page">
    <Heading eyebrow="HUMAN JUDGMENT, WHERE IT MATTERS" title="You have the final say." description="See exactly what will happen, then approve it or say no." />
    <div className="tabs" role="group" aria-label="Filter requests">{TABS.map(name => <button key={name} aria-pressed={status === name} className={status === name ? "selected" : ""}
      onClick={() => { setNotice(""); setStatus(name); }}>{sentence(name)}</button>)}</div>
    <Alert error={error} retry={load} />
    {notice && <p className="t-done" role="status">{notice}</p>}
    {!rows && !error && <Waiting />}
    {rows?.map(item => <Card key={item.id} approval={item} organizationId={organizationId} canDecide={can("approvals:decide")} chosen={item.id === focusId}
      onDecided={async said => { setNotice(said); await load(); }} />)}
    {rows?.length === 0 && <div className="panel"><div className="empty-state"><h3>{status === "pending" ? "Nothing waiting on you." : `No ${status} requests`}</h3>
      <p>{status === "pending" ? "When something needs your decision, it appears here with exactly what will happen." : "Every decision stays in your activity history."}</p></div></div>}
  </div>;
}
