"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";
import Icon from "./icon";
import { KEYED_PROVIDERS } from "./key-connect";
import {
  activeConnection, Alert, environmentLabel, Heading, human, PROVIDER_KIND, SETUP_ID, Section, Tag, useOwnerResource,
  useQueryValue, Waiting, type ConnectionRow, type ProviderCatalog, type ProviderInfo,
} from "./business-ui";

type Endpoint = { id: string; provider: string; connection_id: string; status: string; environment: string; created_at: string };
type WebhookEvent = { id: string; provider: string; event_type: string; status: string; environment: string; received_at?: string; created_at?: string };

function availability(info: ProviderInfo) {
  if (info.kind === "native") return "Connect this account from Connections. Gluons verifies the account before any automation can use it.";
  if (info.kind === "recommendation_only") return `Gluons cannot connect to ${info.display_name}. Plans name it so you can set it up yourself.`;
  if (info.kind === "simulator_only") return `${info.display_name} runs only in the offline simulator in this release.`;
  if (info.kind === "bridge") return `${info.display_name} works through a bridge. Gluons records bridged events and cannot act inside the platform.`;
  if (info.connector_available && info.live_connection) {
    return `Gluons can act on ${info.display_name} through the gateway once an automation has your signed policy.`;
  }
  return info.simulator_available
    ? `Real ${info.display_name} accounts cannot be connected yet. The offline simulator shows how the workflow behaves.`
    : `Real ${info.display_name} accounts cannot be connected yet, and no offline simulator exists for it.`;
}

function ProviderRow({ info, connection, setupId }: { info: ProviderInfo; connection: ConnectionRow | null; setupId: string | null }) {
  const kind = PROVIDER_KIND[info.kind] || { label: human(info.kind), tone: "neutral" as const };
  const mode = connection ? environmentLabel(connection.environment) : null;
  return <Link className="automation-row provider-row" href={`/providers/${info.id}${setupId ? `?setup=${setupId}` : ""}`}>
    <span className="row-icon"><Icon name="link" /></span>
    <div className="automation-name"><strong>{info.display_name}</strong>
      <small>{info.notice || (info.regions.includes("global") ? "Available globally" : `Regions: ${info.regions.join(", ")}`)}</small></div>
    <Tag tone={kind.tone}>{kind.label}</Tag>
    {mode ? <Tag tone={mode.tone}>{mode.label}</Tag> : <Tag>Not connected</Tag>}
    <Icon name="chevron" size={16} />
  </Link>;
}

/** Every provider Gluons knows, grouped by setup area, with honest availability labels. */
export function Providers({ organizationId }: { organizationId: string }) {
  const catalog = useOwnerResource<ProviderCatalog>("/v1/providers", organizationId);
  const connections = useOwnerResource<{ connections: ConnectionRow[] }>("/v1/connections", organizationId);
  const { value: setupId } = useQueryValue("setup", SETUP_ID);
  const rows = connections.data?.connections || [];
  return <>
    {setupId && <Link className="back-link" href={`/setup?session=${setupId}`}>← Back to setup</Link>}
    <Heading eyebrow="PROVIDERS" title="Every tool, labelled honestly."
      description="See which providers Gluons can act on, which run only in the simulator, and which are recommendations you set up yourself." />
    <Alert error={catalog.error || connections.error} retry={() => { void catalog.load(); void connections.load(); }} />
    {catalog.loading && !catalog.data && <Waiting />}
    {(catalog.data?.areas || []).map(area => {
      const providers = (catalog.data?.providers || []).filter(item => item.areas.includes(area.id));
      if (!providers.length) return null;
      return <Section key={area.id} title={area.label} meta={<span className="subtle">{providers.length}</span>}>
        <p className="body-copy">{area.description}</p>
        <div className="automation-list">{providers.map(info => <ProviderRow key={info.id} info={info}
          connection={activeConnection(rows, info.id)} setupId={setupId} />)}</div>
      </Section>;
    })}
  </>;
}

/** One provider: what Gluons can do with it, its connection and its signed webhook traffic. */
export function ProviderDetail({ providerId, organizationId, can }: {
  providerId: string; organizationId: string; can: (permission: string) => boolean;
}) {
  const catalog = useOwnerResource<ProviderCatalog>("/v1/providers", organizationId);
  const connections = useOwnerResource<{ connections: ConnectionRow[] }>("/v1/connections", organizationId);
  const endpoints = useOwnerResource<{ endpoints: Endpoint[] }>(can("connections:read") ? "/v1/providers/webhook-endpoints" : null, organizationId);
  const events = useOwnerResource<{ events: WebhookEvent[] }>(
    can("connections:read") ? `/v1/providers/webhook-events?provider=${encodeURIComponent(providerId)}&limit=20` : null, organizationId);
  const { value: setupId } = useQueryValue("setup", SETUP_ID);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const back = setupId ? <Link className="back-link" href={`/setup?session=${setupId}`}>← Back to setup</Link>
    : <Link className="back-link" href="/providers">← All providers</Link>;

  if (catalog.loading && !catalog.data) return <>{back}<Waiting /></>;
  const info = catalog.data?.providers.find(item => item.id === providerId);
  if (!info) return <>{back}<Alert error={catalog.error || "Gluons does not know this provider."} retry={catalog.error ? () => void catalog.load() : undefined} /></>;
  const areas = new Map((catalog.data?.areas || []).map(area => [area.id, area.label]));
  const mine = (connections.data?.connections || []).filter(row => row.provider === info.id);
  const active = activeConnection(mine, info.id);
  const kind = PROVIDER_KIND[info.kind] || { label: human(info.kind), tone: "neutral" as const };
  const canSimulate = info.simulator_available && ["connector", "bridge", "simulator_only"].includes(info.kind);
  const hasSimulator = mine.some(row => row.environment === "simulator" && row.status === "connected");
  const providerEndpoints = (endpoints.data?.endpoints || []).filter(item => item.provider === info.id);

  async function connectSimulator() {
    setBusy(true);
    setError(null);
    setNotice("");
    try {
      await api(`/v1/providers/${encodeURIComponent(info!.id)}/simulator-connection`, { method: "POST", expectedOrganization: organizationId });
      setNotice(`${info!.display_name} simulator connected. It has no real account, and its results are labelled simulator.`);
    } catch (err) { setError((err as Error).message); }
    finally { await connections.load(); setBusy(false); }
  }

  return <>
    {back}
    <Heading eyebrow={info.areas.map(area => areas.get(area) || human(area)).join(" · ").toUpperCase()} title={info.display_name}
      description={availability(info)} action={<Tag tone={kind.tone}>{kind.label}</Tag>} />
    {info.notice && <div className="notice-box" role="note"><Icon name="alert" size={17} /><span>{info.notice}</span></div>}
    <Alert error={error || connections.error} retry={connections.error ? () => void connections.load() : undefined} />
    {notice && <div className="success-box" role="status"><Icon name="check" />{notice}</div>}
    <div className="detail-grid">
      <Section title="Connection">
        {mine.length ? mine.map(row => {
          const mode = environmentLabel(row.environment);
          return <div key={row.id} className="connection-row">
            <span className="row-icon"><Icon name="link" /></span>
            <div className="grow"><strong>{row.account_display || info.display_name}</strong><small>{human(row.status)}</small></div>
            <Tag tone={mode.tone}>{mode.label}</Tag>
          </div>;
        }) : <p className="body-copy">No {info.display_name} connection yet.</p>}
        {active && <p className="small-print">Connecting an account grants nothing. Each automation still needs your signed policy to act.</p>}
        {canSimulate && !hasSimulator && can("connections:manage") && <button className="button primary" disabled={busy}
          onClick={() => void connectSimulator()}>{busy ? "Connecting…" : "Connect simulator"}</button>}
        {canSimulate && !can("connections:manage") && <p className="small-print">Ask the business owner to connect this provider.</p>}
        {info.kind === "native" && <Link className="button secondary" href="/connections">Open connections</Link>}
        {info.live_connection && KEYED_PROVIDERS.has(info.id) && can("connections:manage") &&
          <Link className="button secondary" href={`/connect/${encodeURIComponent(info.id)}`}>Connect your {info.display_name} account</Link>}
      </Section>
      <Section title="Details">
        <dl className="facts">
          <div><dt>Sign-in method</dt><dd>{human(info.auth)}</dd></div>
          <div><dt>Regions</dt><dd>{info.regions.join(", ")}</dd></div>
          <div><dt>Gluons actions</dt><dd>{info.connector_available ? (info.live_connection ? "Available through the gateway" : "Simulator only until real accounts can connect") : "None yet"}</dd></div>
          <div><dt>Offline simulator</dt><dd>{info.simulator_available ? "Available" : "Not available"}</dd></div>
          <div><dt>Signed webhooks</dt><dd>{info.webhook_ingress ? "Verified before processing" : info.webhooks ? "Not verified by Gluons yet" : "Not sent"}</dd></div>
        </dl>
      </Section>
    </div>
    {info.webhook_ingress && can("connections:read") && <Section title="Webhook deliveries">
      <Alert error={endpoints.error || events.error} />
      {providerEndpoints.length ? <ul className="plain-list">{providerEndpoints.map(item => <li key={item.id} className="inline-between">
        <span className="mono">{item.id}</span><span><Tag tone={environmentLabel(item.environment).tone}>{environmentLabel(item.environment).label}</Tag>
          <Tag tone={item.status === "active" ? "green" : "neutral"}>{human(item.status)}</Tag></span>
      </li>)}</ul> : <p className="body-copy">No webhook endpoint for this provider.</p>}
      {(events.data?.events || []).length > 0 && <ul className="plain-list">{(events.data?.events || []).map(item => <li key={item.id} className="inline-between">
        <span>{item.event_type}</span><Tag tone={item.status === "dead_letter" ? "red" : item.status === "processed" ? "green" : "neutral"}>{human(item.status)}</Tag>
      </li>)}</ul>}
    </Section>}
  </>;
}
