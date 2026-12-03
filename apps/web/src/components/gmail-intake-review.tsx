"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Brand } from "./icon";

type IntakeReview = {
  status: "awaiting_owner" | "approved";
  version: number;
  account_display: string;
  task_name: string | null;
  task_id: string;
  labels: string[];
};

export default function GmailIntakeReview({ id, organizationId, organizationName, canAuthorize }: {
  id: string;
  organizationId: string;
  organizationName: string;
  canAuthorize: boolean;
}) {
  const path = `/v1/setup-sessions/${id}/gmail-intake`;
  const [review, setReview] = useState<IntakeReview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setBusy(true);
    setReview(null);
    setError("");
    try {
      setReview(await api<IntakeReview>(path, { expectedOrganization: organizationId }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }, [organizationId, path]);

  useEffect(() => { if (canAuthorize) void load(); }, [canAuthorize, load]);

  async function approve(version: number) {
    setBusy(true);
    try {
      setReview(await api<IntakeReview>(path, {
        method: "POST",
        body: { expected_version: version },
        expectedOrganization: organizationId,
      }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <main className="onboarding-page"><Brand /><div className="onboarding-card">
    <h1>Review Gmail order intake</h1>
    <p>Business <strong>{organizationName}</strong></p>
    {!canAuthorize && <p>The business owner can complete this review.</p>}
    {canAuthorize && busy && !review && <p role="status">Loading review…</p>}
    {error && <div className="error-box" role="alert">
      <span>{error}</span><button className="text-button" onClick={() => void load()} disabled={busy}>Reload review</button>
    </div>}
    {review && <>
      <p>Mailbox <strong>{review.account_display}</strong></p>
      <p>Order workflow <strong>{review.task_name || review.task_id}</strong></p>
      <p>Labels included in read-only polling</p>
      <ul aria-label="Gmail labels">{review.labels.map(label => <li key={label}>{label === "INBOX" ? "INBOX (entire inbox)" : label}</li>)}</ul>
      <p>Order writes and email sending require separate authorization.</p>
      {review.status === "approved"
        ? <p role="status">Gmail label access approved. Return to your chat to continue.</p>
        : <button className="button primary wide" disabled={busy || !!error} onClick={() => void approve(review.version)}>
          {busy ? "Approving…" : "Approve Gmail label access"}
        </button>}
    </>}
  </div></main>;
}
