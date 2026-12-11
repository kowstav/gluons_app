"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useState } from "react";
import { api } from "@/lib/api";
import { Brand } from "./icon";
import { Alert, Waiting, useOwnerResource } from "./business-ui";

/** Providers an owner connects by pasting an API key. The API decides which are switched on. */
export const KEYED_PROVIDERS = new Set([
  "paddle", "razorpay", "calcom", "klaviyo", "ghost", "cjdropshipping", "printify", "printful", "shippo", "shiprocket",
  "teachable", "circle", "loop_returns", "beehiiv",
]);

type KeyField = { name: string; label: string; secret: boolean; optional: boolean; hint: string };
type KeySession = {
  status: string; title?: string; instructions?: string; fields?: KeyField[]; next_step?: string | null;
  connection_id?: string | null;
  account?: { display: string; status: string; confirmed: boolean; environment: string; detail?: string | null };
};

/** Starts a key connection from Gluons Web and moves to its setup page. */
export function KeyConnectStart({ provider, organizationId, organizationName, canAuthorize }: {
  provider: string; organizationId: string; organizationName: string; canAuthorize: boolean;
}) {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function begin() {
    setBusy(true);
    setError(null);
    try {
      const setup = await api<{ session_id: string }>("/v1/connections/sessions", {
        method: "POST", body: { provider, capabilities: [] }, expectedOrganization: organizationId,
      });
      if (!/^cns_[a-f0-9]{24}$/.test(setup.session_id)) throw new Error("Gluons did not return a valid setup session.");
      router.replace(`/connect/${provider}/${setup.session_id}`);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return <main className="onboarding-page"><Brand /><div className="onboarding-card">
    <h1>Connect an account</h1>
    <p>Business <strong>{organizationName}</strong></p>
    <Alert error={error} />
    {canAuthorize ? <button className="button primary wide" disabled={busy} onClick={() => void begin()}>
      {busy ? "Starting setup…" : "Start setup"}
    </button> : <p>The business owner can complete this connection.</p>}
  </div></main>;
}

/** The owner pastes a provider key here, never in a chat. Gluons checks it with one read before storing it. */
export function KeyConnectHandoff({ provider, id, organizationId, organizationName, canAuthorize }: {
  provider: string; id: string; organizationId: string; organizationName: string; canAuthorize: boolean;
}) {
  const path = `/v1/connections/sessions/${id}`;
  const { data, error, loading, load } = useOwnerResource<KeySession>(path, organizationId);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const title = data?.title || "this provider";

  async function post(actionPath: string, body?: Record<string, unknown>) {
    setBusy(true);
    setFailure(null);
    try {
      await api(actionPath, { method: "POST", body, expectedOrganization: organizationId });
      await load();
    } catch (err) {
      setFailure((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const fields: Record<string, string> = {};
    for (const field of data?.fields || []) {
      const value = String(form.get(field.name) || "").trim();
      if (value) fields[field.name] = value;
    }
    event.currentTarget.reset();
    void post(`${path}/credentials`, { fields });
  }

  return <main className="onboarding-page"><Brand /><div className="onboarding-card">
    <h1>Connect {title}</h1>
    <p>Business <strong>{organizationName}</strong></p>
    <Alert error={error || failure} retry={error ? () => void load() : undefined} />
    {loading && !data && <Waiting />}
    {data?.status === "requires_external_authorization" && canAuthorize && <form onSubmit={submit}>
      {data.instructions && <p>{data.instructions}</p>}
      {(data.fields || []).map(field => <label key={field.name}>{field.label}{field.optional ? " (optional)" : ""}
        <input name={field.name} type={field.secret ? "password" : "text"} autoComplete="off" spellCheck={false}
          maxLength={4096} required={!field.optional} />
        {field.hint && <small>{field.hint}</small>}
      </label>)}
      <p className="small-print">Gluons makes one read-only request to {title} to check the key, then keeps it encrypted.
        It is never shown again, and it never reaches an assistant.</p>
      <button className="button primary wide" disabled={busy}>{busy ? "Checking…" : "Check and connect"}</button>
    </form>}
    {data?.status === "requires_external_authorization" && !canAuthorize && <p>The business owner can complete this connection.</p>}
    {data?.status === "needs_configuration" && <p>{data.next_step}</p>}
    {data && ["expired", "cancelled"].includes(data.status) && <p>Start a new {title} connection.</p>}
    {data?.account?.status === "connected" && <>
      <p>{title} account <strong>{data.account.display}</strong> · {data.account.environment === "production" ? "Production" : "Sandbox"}</p>
      {data.account.detail && <p className="small-print">{data.account.detail}</p>}
      {data.account.confirmed ? <p role="status">Account confirmed. Connecting grants nothing: each automation still needs your signed policy.</p> : <>
        <p>Confirm that this is the account you want Gluons to use.</p>
        {data.connection_id && <button className="button primary wide" disabled={busy || !canAuthorize}
          onClick={() => void post(`/v1/connections/${data.connection_id}/confirm`)}>Confirm {title} account</button>}
      </>}
    </>}
    {data?.account && data.account.status !== "connected" && <p>Start a new {title} connection with a current key.</p>}
    <p className="small-print"><a href={`/providers/${encodeURIComponent(provider)}`}>Back to {title}</a></p>
  </div></main>;
}
