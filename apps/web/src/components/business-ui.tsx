"use client";

import { ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import Icon from "./icon";

/** Shared pieces for the discovery, blueprint, setup and provider pages. */

export const human = (text: unknown) => String(text ?? "—").replaceAll("_", " ");
export const usd = (value: number) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(value);

export type Tone = "green" | "amber" | "red" | "neutral";

export function Tag({ children, tone = "neutral" }: { children: ReactNode; tone?: Tone }) {
  return <span className={`badge ${tone}`}><span />{children}</span>;
}

export function Alert({ error, retry }: { error: string | null; retry?: () => void }) {
  if (!error) return null;
  return <div className="error-box" role="alert"><Icon name="alert" /><span>{error}</span>
    {retry && <button type="button" className="text-button" onClick={retry}>Try again</button>}
  </div>;
}

export function Heading({ eyebrow, title, description, action }: {
  eyebrow: string; title: string; description: string; action?: ReactNode;
}) {
  return <div className="page-title"><div><div className="eyebrow">{eyebrow}</div><h1>{title}</h1><p>{description}</p></div>{action}</div>;
}

export function Waiting({ label = "Loading…" }: { label?: string }) {
  return <div className="loading" role="status"><span className="spinner" />{label}</div>;
}

export function Section({ title, meta, children }: { title: string; meta?: ReactNode; children: ReactNode }) {
  return <section className="panel"><div className="panel-heading"><h2>{title}</h2>{meta}</div><div className="panel-body">{children}</div></section>;
}

/** Reads one API resource for the active business. A late answer from an earlier path is ignored. */
export function useOwnerResource<T>(path: string | null, organizationId: string) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(Boolean(path));
  const request = useRef(0);
  const load = useCallback(async () => {
    if (!path) { setLoading(false); return; }
    const id = ++request.current;
    setLoading(true);
    setError(null);
    try {
      const value = await api<T>(path, { expectedOrganization: organizationId });
      if (id === request.current) setData(value);
    } catch (err) {
      if (id === request.current) setError((err as Error).message);
    } finally {
      if (id === request.current) setLoading(false);
    }
  }, [path, organizationId]);
  useEffect(() => {
    void load();
    return () => { request.current++; };
  }, [load]);
  return { data, error, loading, load };
}

/** A query value from the current address, read only in the browser. */
export function useQueryValue(name: string, pattern: RegExp) {
  const [value, setValue] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const found = new URLSearchParams(window.location.search).get(name);
    setValue(found && pattern.test(found) ? found : null);
    setReady(true);
  }, [name, pattern]);
  return { value, ready };
}

export const SETUP_ID = /^set_[A-Za-z0-9]{6,40}$/;
export const DISCOVERY_ID = /^dis_[A-Za-z0-9]{6,40}$/;

/** The label every connection carries: simulator, sandbox or live. */
export function environmentLabel(environment: string): { label: string; tone: Tone } {
  if (environment === "simulator") return { label: "Simulator", tone: "amber" };
  if (["sandbox", "test", "staging"].includes(environment)) return { label: "Sandbox", tone: "amber" };
  if (["production", "live"].includes(environment)) return { label: "Live", tone: "green" };
  return { label: human(environment), tone: "neutral" };
}

export const PROVIDER_KIND: Record<string, { label: string; tone: Tone }> = {
  native: { label: "Gluons connection", tone: "green" },
  connector: { label: "Connector", tone: "neutral" },
  bridge: { label: "Bridge only", tone: "amber" },
  simulator_only: { label: "Simulation only", tone: "amber" },
  recommendation_only: { label: "Recommendation only", tone: "neutral" },
};

export type ProviderInfo = {
  id: string; display_name: string; areas: string[]; kind: string; auth: string; regions: string[];
  notice: string | null; webhooks: boolean; connector_available: boolean; simulator_available: boolean; live_connection: boolean;
  webhook_ingress: boolean; webhook_secret_source: string | null;
};
export type SetupArea = { id: string; label: string; description: string };
export type ProviderCatalog = { providers: ProviderInfo[]; areas: SetupArea[] };
export type ConnectionRow = {
  id: string; provider: string; account_display: string | null; status: string; environment: string;
  account_confirmed: boolean; version: number;
};

/** The live connection Gluons would use for a provider, if any. */
export function activeConnection(connections: ConnectionRow[], provider: string) {
  return connections.find(row => row.provider === provider && row.status === "connected") || null;
}
