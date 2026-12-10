"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Brand } from "./icon";

type Setup = {
  version: number;
  guidance?: { status: string };
  next_actions: { code: string; owner_url?: string }[];
};

export default function GmailSetup({ id, organizationId, organizationName, canAuthorize }: {
  id: string;
  organizationId: string;
  organizationName: string;
  canAuthorize: boolean;
}) {
  const path = `/v1/setup-sessions/${id}`;
  const [setup, setSetup] = useState<Setup | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setBusy(true);
    setSetup(null);
    setError("");
    try {
      setSetup(await api<Setup>(path, { expectedOrganization: organizationId }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }, [organizationId, path]);

  useEffect(() => { if (canAuthorize) void load(); }, [canAuthorize, load]);

  async function prepare(version: number) {
    setBusy(true);
    try {
      setSetup(await api<Setup>(`${path}/connection/request`, {
        method: "POST",
        expectedOrganization: organizationId,
        idempotencyKey: `gmail-handoff:${id}:${version}`,
        body: { expected_version: version, provider: "gmail", capabilities: ["read_order_messages"] },
      }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const next = setup?.next_actions[0];
  const handoff = next?.code === "continue_connection" && /^\/setup\/cns_[a-f0-9]{24}$/.test(next.owner_url || "")
    ? next.owner_url : null;
  const canPrepare = setup?.guidance?.status === "needs_connection" && next?.owner_url === `/connect/gmail/${id}`;

  return <main className="onboarding-page"><Brand /><div className="onboarding-card">
    <h1>Connect Gmail to your workflow</h1>
    <p>Business <strong>{organizationName}</strong></p>
    {!canAuthorize && <p>The business owner can complete this connection.</p>}
    {canAuthorize && busy && !setup && <p role="status">Loading setup…</p>}
    {error && <div className="error-box" role="alert">
      <span>{error}</span><button className="text-button" onClick={() => void load()} disabled={busy}>Reload setup</button>
    </div>}
    {canAuthorize && setup && !error && <>
      {next?.code === "configure_provider" ? <p>Google OAuth must be configured before Gmail can connect.</p>
        : handoff ? <Link className="button primary wide" href={handoff}>Continue Gmail setup</Link>
          : canPrepare ? <>
            <p>This requests read-only Gmail access. You review mailbox labels separately before intake starts.</p>
            <button className="button primary wide" disabled={busy} onClick={() => void prepare(setup.version)}>
              {busy ? "Preparing Gmail…" : "Prepare Gmail connection"}
            </button>
          </> : <p>Return to your chat to review the next step for this workflow.</p>}
    </>}
  </div></main>;
}
