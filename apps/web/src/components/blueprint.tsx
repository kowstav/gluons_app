"use client";

import Link from "next/link";
import { useState } from "react";
import { api, type Automation } from "@/lib/api";
import Icon from "./icon";
import {
  activeConnection, Alert, environmentLabel, Heading, human, PROVIDER_KIND, SETUP_ID, Section, Tag, useOwnerResource,
  useQueryValue, Waiting, type ConnectionRow, type ProviderCatalog,
} from "./business-ui";

type ChecklistItem = {
  id: string; title: string; status: string; requires: string; phase?: string; phase_label?: string;
  setup_area?: string | null; skill?: string | null;
};
type StackEntry = { primary: string; alternatives: string[]; also_uses: string[]; source?: string; why?: string | null };
type Warning = { id: string; severity: string; title: string; message?: string; mitigation?: string };
type LaunchPlan = {
  id: string; goal: string; stage: string; branch_status: string | null; version: number; country: string | null;
  checklist: ChecklistItem[];
  state: {
    archetype?: { id: string; display_name: string; version: string };
    guardrails?: Record<string, unknown>; providers?: Record<string, StackEntry>; setup_areas?: string[];
    automation_ids?: string[]; setup_session_id?: string; risk_warnings?: Warning[];
    acknowledged_warnings?: { callout_id: string; title: string; severity: string }[];
    payment_rail?: Record<string, unknown> | null;
  };
};
type BlueprintAutomation = Automation & { trigger?: { kind?: string; initial_state?: string; seconds?: number; at?: string; weekdays?: number[]; provider?: string; event_types?: string[] } };

const WAITING_FOR_OWNER = new Set(["draft", "configuring", "ready", "awaiting_activation"]);
const STOPPABLE = new Set(["trial_shadow", "trial_replay", "active", "waiting_external"]);

function value(raw: unknown): string {
  if (Array.isArray(raw)) return raw.map(item => human(item)).join(", ");
  if (typeof raw === "boolean") return raw ? "Yes" : "No";
  if (raw && typeof raw === "object") return Object.entries(raw).map(([key, item]) => `${human(key)}: ${value(item)}`).join("; ");
  return human(raw);
}

function triggerText(automation: BlueprintAutomation) {
  const trigger = automation.trigger || {};
  if (trigger.kind === "interval" && trigger.seconds) {
    const days = trigger.seconds / 86400;
    return Number.isInteger(days) ? `Every ${days === 1 ? "day" : `${days} days`}` : `Every ${Math.round(trigger.seconds / 3600)} hours`;
  }
  if (trigger.kind === "daily" && trigger.at) return `${trigger.weekdays?.length && trigger.weekdays.length < 7
    ? trigger.weekdays.map(day => ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][day]).join(", ") : "Every day"} at ${trigger.at}, your business's time`;
  if (trigger.kind === "provider_event") return `When ${human(trigger.provider)} sends ${(trigger.event_types || []).join(", ")}`;
  return "When you start it";
}

/** All business blueprints, newest first. */
export function BlueprintList({ organizationId }: { organizationId: string }) {
  const { data, error, loading, load } = useOwnerResource<{ plans: LaunchPlan[] }>("/v1/business-launch/plans", organizationId);
  const plans = (data?.plans || []).filter(plan => plan.state.archetype);
  return <>
    <Heading eyebrow="BUSINESS BLUEPRINTS" title="Your launch plans."
      description="Each blueprint holds a 30-day checklist, the guardrails for that business and its paused automations."
      action={<Link className="button primary" href="/discover"><Icon name="plus" size={16} />Plan a business</Link>} />
    <Alert error={error} retry={() => void load()} />
    {loading ? <Waiting /> : plans.length ? <Section title="Blueprints">
      {plans.map(plan => <Link key={plan.id} className="automation-row" href={`/blueprint/${plan.id}`}>
        <span className="row-icon"><Icon name="layers" /></span>
        <div className="automation-name"><strong>{plan.goal}</strong><small>{plan.state.archetype?.display_name}</small></div>
        <Tag>{human(plan.stage).toLowerCase()}</Tag><Icon name="chevron" size={16} />
      </Link>)}
    </Section> : <Section title="No blueprints yet">
      <p className="body-copy">Answer a few questions and Gluons builds a plan for the business type you choose.</p>
      <Link className="button primary" href="/discover">Start discovery<Icon name="arrow" size={16} /></Link>
    </Section>}
  </>;
}

/** One launch plan: milestones, guardrails, providers and automations awaiting the owner. */
export function Blueprint({ planId, organizationId, can }: { planId: string; organizationId: string; can: (permission: string) => boolean }) {
  const plan = useOwnerResource<LaunchPlan>(`/v1/business-launch/plans/${encodeURIComponent(planId)}`, organizationId);
  const automations = useOwnerResource<{ automations: BlueprintAutomation[] }>("/v1/automations", organizationId);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState("");

  if (plan.loading && !plan.data) return <Waiting label="Loading the blueprint…" />;
  if (!plan.data) return <><Link className="back-link" href="/blueprint">← All blueprints</Link><Alert error={plan.error} retry={() => void plan.load()} /></>;
  const current = plan.data;
  const ids = current.state.automation_ids || [];
  const rows = (automations.data?.automations || []).filter(row => ids.includes(row.id))
    .sort((a, b) => ids.indexOf(a.id) - ids.indexOf(b.id));
  const phases = new Map<string, ChecklistItem[]>();
  for (const item of current.checklist) {
    const label = item.phase_label || "Milestones";
    phases.set(label, [...(phases.get(label) || []), item]);
  }
  const setupId = current.state.setup_session_id;

  async function command(automation: BlueprintAutomation, action: "start-trial" | "pause") {
    setBusy(automation.id);
    setError(null);
    setNotice("");
    try {
      await api(`/v1/automations/${automation.id}/${action}`, {
        method: "POST", expectedOrganization: organizationId,
        body: action === "start-trial" ? { mode: "shadow", expected_version: automation.version } : { expected_version: automation.version },
      });
      setNotice(action === "start-trial"
        ? `${automation.name} is running a shadow test in the simulator. It makes no external writes. Open it to send a test case.`
        : `${automation.name} paused. New work stops; an action already in progress may still finish.`);
    } catch (err) { setError((err as Error).message); }
    finally { await automations.load(); setBusy(null); }
  }

  return <>
    <Link className="back-link" href="/blueprint">← All blueprints</Link>
    <Heading eyebrow={current.state.archetype?.display_name?.toUpperCase() || "BUSINESS BLUEPRINT"} title={current.goal}
      description="A planning blueprint built from your answers and catalog guidance. Estimates are not measured results."
      action={<Tag tone="amber">Planning only</Tag>} />
    <Alert error={error || automations.error} retry={automations.error ? () => void automations.load() : undefined} />
    {notice && <div className="success-box" role="status"><Icon name="check" />{notice}</div>}
    <div className="detail-grid">
      <div>
        <Section title="30-day milestones">
          {[...phases].map(([label, items]) => <div key={label} className="milestone-phase">
            <h3>{label}</h3>
            <ul className="plain-list">{items.map(item => <li key={item.id} className="inline-between">
              <span>{item.title}</span><Tag tone={item.status === "done" ? "green" : "neutral"}>{human(item.status)}</Tag>
            </li>)}</ul>
          </div>)}
        </Section>
        <Section title="Automations" meta={<span className="subtle">{rows.length} prepared</span>}>
          <p className="body-copy">Each automation starts paused. A shadow test runs in the simulator with no external writes and needs no approval. Running for real needs your signed action policy.</p>
          {automations.loading && !automations.data && <Waiting />}
          {rows.map(row => {
            const waiting = WAITING_FOR_OWNER.has(row.status);
            return <article key={row.id} className="blueprint-automation" aria-label={row.name}>
              <div className="inline-between">
                <Link className="feed-post-title" href={`/automations/${row.id}`}>{row.name}</Link>
                <Tag tone={waiting ? "amber" : STOPPABLE.has(row.status) ? "green" : "neutral"}>
                  {waiting ? "Paused (awaiting owner approval)" : human(row.status)}
                </Tag>
              </div>
              <p className="subtle">{human(row.skill_id)} · {triggerText(row)} · {human(row.mode)}</p>
              <div className="button-row">
                {can("trials:write") && waiting && <button className="button secondary compact" disabled={busy !== null}
                  aria-label={`Test ${row.name} in simulator`} onClick={() => void command(row, "start-trial")}>
                  <Icon name="play" size={14} />{busy === row.id ? "Starting…" : "Test in simulator"}
                </button>}
                {can("policies:write") && <Link className="button secondary compact" href={`/automations/${row.id}/policy`}
                  aria-label={`Review and approve ${row.name}`}><Icon name="shield" size={14} />Review and approve</Link>}
                {can("tasks:control") && STOPPABLE.has(row.status) && <button className="button danger-outline compact"
                  disabled={busy !== null} aria-label={`Pause ${row.name}`} onClick={() => void command(row, "pause")}>
                  <Icon name="pause" size={14} />Pause
                </button>}
                {row.status.startsWith("trial_") && <Link className="text-button" href={`/automations/${row.id}`}>Send a test case</Link>}
              </div>
            </article>;
          })}
        </Section>
      </div>
      <div>
        {setupId && <Section title="Setup">
          <p className="body-copy">Connect the providers this business needs. Connecting an account grants nothing until you approve an automation.</p>
          <Link className="button primary wide" href={`/setup?session=${encodeURIComponent(setupId)}`}>Open setup<Icon name="arrow" size={16} /></Link>
        </Section>}
        <Section title="Guardrails">
          <dl className="facts">{Object.entries(current.state.guardrails || {}).map(([key, raw]) => <div key={key}>
            <dt>{human(key)}</dt><dd>{value(raw)}</dd></div>)}</dl>
          <p className="small-print">Guardrails come from this blueprint and are enforced by the server. They can be tightened, never loosened, from chat or this page.</p>
        </Section>
        <Section title="Providers">
          {Object.entries(current.state.providers || {}).map(([area, entry]) => <div key={area} className="requirement">
            <span className="row-icon"><Icon name="link" /></span>
            <div><strong>{human(area)}</strong><p>{human(entry.primary)}{entry.also_uses.length ? ` · also ${entry.also_uses.map(human).join(", ")}` : ""}</p>
              {entry.why && <small>{entry.why}</small>}</div>
            <Link className="text-button" href={`/providers/${entry.primary}${setupId ? `?setup=${encodeURIComponent(setupId)}` : ""}`}>Details</Link>
          </div>)}
        </Section>
        {(current.state.risk_warnings || []).length > 0 && <Section title="Risks to watch">
          <ul className="plain-list">{(current.state.risk_warnings || []).map(item => <li key={item.id}>
            <strong>{item.title}.</strong> {item.mitigation || item.message}</li>)}</ul>
          {(current.state.acknowledged_warnings || []).length > 0 && <p className="small-print">
            You acknowledged: {(current.state.acknowledged_warnings || []).map(item => item.title).join("; ")}.</p>}
        </Section>}
      </div>
    </div>
  </>;
}

type SetupSession = {
  id: string; status: string; launch_plan_id: string | null; archetype_id?: string; setup_areas?: string[];
  required_providers?: Record<string, string>; expires_at: string; notice: string;
};

/** The setup a blueprint created: only that business type's areas and chosen providers. */
export function BlueprintSetup({ organizationId }: { organizationId: string }) {
  const { value: setupId, ready } = useQueryValue("session", SETUP_ID);
  const setup = useOwnerResource<SetupSession>(setupId ? `/v1/setup-sessions/${setupId}` : null, organizationId);
  const sessions = useOwnerResource<{ setup_sessions?: SetupSession[]; sessions?: SetupSession[] }>(
    ready && !setupId ? "/v1/setup-sessions" : null, organizationId);
  const catalog = useOwnerResource<ProviderCatalog>("/v1/providers", organizationId);
  const connections = useOwnerResource<{ connections: ConnectionRow[] }>("/v1/connections", organizationId);
  const heading = <Heading eyebrow="BUSINESS SETUP" title="Connect what this business needs."
    description="Each area lists the provider your blueprint chose. Simulator, sandbox and live connections are always labelled." />;

  if (!ready) return <>{heading}<Waiting /></>;
  if (!setupId) {
    const list = (sessions.data?.setup_sessions || sessions.data?.sessions || []).filter(item => item.archetype_id);
    return <>{heading}<Alert error={sessions.error} retry={() => void sessions.load()} />
      {sessions.loading ? <Waiting /> : list.length ? <Section title="Blueprint setups">
        {/* A full load: the query changes while the path stays /setup. */}
        {list.map(item => <a key={item.id} className="automation-row" href={`/setup?session=${item.id}`}>
          <span className="row-icon"><Icon name="link" /></span>
          <div className="automation-name"><strong>{human(item.archetype_id)}</strong><small>{(item.setup_areas || []).map(human).join(" · ")}</small></div>
          <Tag tone={item.status === "expired" ? "red" : "neutral"}>{human(item.status)}</Tag><Icon name="chevron" size={16} />
        </a>)}
      </Section> : <Section title="No blueprint setups">
        <p className="body-copy">A setup is created with each business blueprint.</p>
        <Link className="button primary" href="/discover">Plan a business</Link>
      </Section>}
    </>;
  }
  if (setup.loading && !setup.data) return <>{heading}<Waiting /></>;
  if (!setup.data) return <>{heading}<Alert error={setup.error} retry={() => void setup.load()} /></>;
  const current = setup.data;
  const areas = new Map((catalog.data?.areas || []).map(area => [area.id, area]));
  const providers = new Map((catalog.data?.providers || []).map(item => [item.id, item]));
  const rows = connections.data?.connections || [];

  return <>
    {current.launch_plan_id && <Link className="back-link" href={`/blueprint/${current.launch_plan_id}`}>← Back to the blueprint</Link>}
    {heading}
    <Alert error={catalog.error || connections.error} retry={() => { void catalog.load(); void connections.load(); }} />
    {current.status === "expired" && <div className="error-box" role="alert"><Icon name="alert" /><span>This setup expired. Open the blueprint again from discovery to start a new one.</span></div>}
    <Section title="Required providers" meta={<span className="subtle">{(current.setup_areas || []).length} areas</span>}>
      {(current.setup_areas || []).map(areaId => {
        const area = areas.get(areaId);
        const providerId = current.required_providers?.[areaId];
        const info = providerId ? providers.get(providerId) : undefined;
        const connection = providerId ? activeConnection(rows, providerId) : null;
        const kind = info ? PROVIDER_KIND[info.kind] : undefined;
        const mode = connection ? environmentLabel(connection.environment) : null;
        return <div key={areaId} className="requirement setup-area" role="group" aria-label={area?.label || human(areaId)}>
          <span className="row-icon"><Icon name="link" /></span>
          <div className="grow">
            <strong>{area?.label || human(areaId)}</strong>
            <p>{area?.description}</p>
            {info && <p><strong>{info.display_name}</strong> {kind && <Tag tone={kind.tone}>{kind.label}</Tag>}
              {mode ? <Tag tone={mode.tone}>{mode.label}</Tag> : <Tag>Not connected</Tag>}</p>}
            {info?.notice && <small>{info.notice}</small>}
            {!providerId && <small>Choose a provider for this area from the provider list.</small>}
          </div>
          {providerId && <Link className="button secondary compact" href={`/providers/${providerId}?setup=${current.id}`}
            aria-label={`Set up ${info?.display_name || human(providerId)}`}>Set up<Icon name="arrow" size={14} /></Link>}
        </div>;
      })}
    </Section>
    <p className="small-print"><Icon name="shield" size={14} /> {current.notice} Expires {new Date(current.expires_at).toLocaleDateString()}.</p>
  </>;
}
