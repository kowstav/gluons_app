"use client";

import Link from "next/link";
import { ReactNode, useCallback, useEffect, useState } from "react";
import { api, type Automation, type Organization, type Session } from "@/lib/api";
import Icon, { GMark } from "./icon";

export type NavItem = readonly [string, string, string];

const SERVICE_KINDS: Record<string, [string, string]> = {
  printful: ["printer", "Print-on-demand"], printify: ["printer", "Print-on-demand"],
  shopify: ["store", "Storefront"], etsy: ["store", "Marketplace"], tiktok_shop: ["store", "Marketplace"],
  stripe: ["card", "Payments"], razorpay: ["card", "Payments"], paddle: ["card", "Payments"],
  shippo: ["truck", "Shipping"], shiprocket: ["truck", "Shipping"], loop_returns: ["reply", "Returns"],
  klaviyo: ["mail", "Email marketing"], beehiiv: ["mail", "Newsletter"], ghost: ["mail", "Newsletter"],
  gmail: ["mail", "Email"], erpnext: ["box", "Orders and stock"], calcom: ["clock", "Bookings"],
};
const POST_KINDS: Record<string, [string, string]> = {
  order_received: ["tag", "Sales"], cost_drift: ["chart", "Margins"], shipping_exception: ["truck", "Shipping"],
  social_drafts: ["megaphone", "Marketing"], draft_ready: ["feed", "Drafts"], plan_ready: ["layers", "Plan"],
  connection_ready: ["link", "Connections"], return_requested: ["reply", "Returns"], approval_requested: ["shield", "Approvals"],
};
export function postKind(kind: string): [string, string] {
  return POST_KINDS[kind] || [kind.includes("order") ? "tag" : kind.includes("ship") ? "truck" : "bell",
    kind.replaceAll("_", " ").replace(/^\w/, letter => letter.toUpperCase())];
}

export function timeAgo(value: string, now = Date.now()) {
  const minutes = Math.max(0, Math.round((now - new Date(value).getTime()) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h`;
  const days = Math.round(hours / 24);
  return days < 7 ? `${days}d` : new Date(value).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function initials(name: string) {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map(part => part[0]?.toUpperCase()).join("") || "G";
}

function useLoad<T>(path: string | null, organizationId: string) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    if (!path) return;
    try { setData(await api<T>(path, { expectedOrganization: organizationId })); setError(""); }
    catch (err) { setError((err as Error).message); }
  }, [path, organizationId]);
  useEffect(() => { void load(); }, [load]);
  return { data, error, load };
}

export function useDemoMode() {
  const [mode, setMode] = useState({ enabled: false, public: false });
  useEffect(() => {
    api<{ enabled: boolean; public?: boolean }>("/v1/demo")
      .then(value => setMode({ enabled: value.enabled, public: Boolean(value.public) })).catch(() => undefined);
  }, []);
  return mode;
}

export function useDemoStatus() { return useDemoMode().enabled; }

/** The phone-first shell for the three everyday pages: header, page, bottom tabs. */
export function AppShell({ org, pathname, nav, demo, menu, children }: {
  org: Organization | null; pathname: string; nav: readonly NavItem[]; demo: boolean; menu: ReactNode; children: ReactNode;
}) {
  const stopped = Boolean(org?.emergency_stop_at);
  return <div className="g-app">
    <a href="#main-content" className="skip-link">Skip to content</a>
    <header className="g-header">
      <Link href="/live" aria-label="Gluons home"><GMark /></Link>
      <div className="g-header-text">
        <strong>{org?.name || "Your business"}</strong>
        <span className={stopped ? "g-status g-status--stopped" : "g-status"}>
          <span className="g-dot" />{stopped ? "Paused · new actions blocked" : demo ? "Live · demo data and simulators" : "Live · all systems running"}
        </span>
      </div>
      {menu}
    </header>
    <main id="main-content" className="g-main">{children}</main>
    <nav className="g-tabs" aria-label="Main navigation">
      <span className="g-side-brand" aria-hidden="true"><GMark size={30} />Gluons</span>
      {nav.map(([path, label, icon]) => <Link key={path} href={path} aria-current={path === pathname ? "page" : undefined}>
        <Icon name={icon} size={24} /><span>{label}</span>
      </Link>)}
    </nav>
  </div>;
}

type Report = { run_counts: Record<string, number>; daily_runs_utc?: Record<string, number>; denominators: { runs: number }; pending_approvals: number };
type Notice = { id: string; kind: string; severity: string; title: string; created_at: string; acknowledged: boolean };
type ConnectionRow = { id: string; provider: string; account_display: string; status: string; environment: string };

function Sparkline({ values }: { values: number[] }) {
  if (values.length < 2) return null;
  const peak = Math.max(1, ...values);
  const points = values.map((value, index) => `${(index / (values.length - 1)) * 100},${36 - (value / peak) * 32}`).join(" ");
  return <svg className="g-spark" viewBox="0 0 100 38" preserveAspectRatio="none" aria-hidden="true">
    <polyline points={points} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
  </svg>;
}

/** Top of Live: the week's measured work, the latest activity and which automations are on. */
export function LiveSummary({ organizationId, permissions }: { organizationId: string; permissions: string[] }) {
  const can = (permission: string) => permissions.includes(permission);
  const report = useLoad<Report>(can("reports:read") ? "/v1/reports/operational?period_days=7" : null, organizationId);
  const feed = useLoad<{ notifications: Notice[] }>("/v1/notifications", organizationId);
  const connections = useLoad<{ connections: ConnectionRow[] }>(can("connections:read") ? "/v1/connections" : null, organizationId);
  const automations = useLoad<{ automations: Automation[] }>(can("automations:read") ? "/v1/automations" : null, organizationId);
  const days: number[] = [];
  for (let back = 6; back >= 0; back--) {
    const key = new Date(Date.now() - back * 86400000).toISOString().slice(0, 10);
    days.push(report.data?.daily_runs_utc?.[key] || 0);
  }
  const running = (automations.data?.automations || []).filter(item => ["active", "trial_shadow", "trial_replay", "waiting_external"].includes(item.status));
  const needsYou = (feed.data?.notifications || []).filter(item => item.severity === "action" && !item.acknowledged).length
    + (report.data?.pending_approvals || 0);
  const latest = (feed.data?.notifications || []).slice(0, 4);
  return <div className="g-stack">
    <section className="g-card g-kpi" aria-label="This week">
      <span className="g-label">This week</span>
      <strong className="g-kpi-number">{report.data ? report.data.denominators.runs.toLocaleString() : "—"}</strong>
      <span className="g-kpi-caption">runs recorded by your automations</span>
      <Sparkline values={days} />
      <div className="g-kpi-row">
        <div><strong>{running.length}</strong><span>running</span></div>
        <div><strong>{needsYou}</strong><span>need you</span></div>
        <div><strong>{connections.data?.connections.length ?? "—"}</strong><span>connected</span></div>
      </div>
    </section>
    {latest.length > 0 && <section className="g-card" aria-label="Latest activity">
      <span className="g-label">Latest activity</span>
      <ul className="g-list">{latest.map(item => <li key={item.id}>
        <span className={item.severity === "action" && !item.acknowledged ? "g-dot g-dot--amber" : "g-dot"} />
        <div><strong>{item.title}</strong><span>{postKind(item.kind)[1]}</span></div>
        <time dateTime={item.created_at}>{timeAgo(item.created_at)}</time>
      </li>)}</ul>
    </section>}
    {running.length > 0 && <section className="g-card" aria-label="Automations">
      <span className="g-label">Automations</span>
      <div className="g-pills">{running.map(item => <Link key={item.id} href={`/tasks/${item.id}`} className="g-pill">
        <span className={item.status === "waiting_external" ? "g-dot g-dot--amber" : "g-dot"} />
        {item.name}{item.mode === "shadow" && <em>shadow</em>}
      </Link>)}</div>
    </section>}
  </div>;
}

/** Page 3: who you are, what is connected, and where advanced settings live. */
function SampleData({ organizationId }: { organizationId: string }) {
  const [state, setState] = useState<"" | "busy" | "done" | string>("");
  const mode = useLoad<{ samples?: boolean }>("/v1/demo", organizationId);
  if (!mode.data?.samples) return null;
  async function add() {
    setState("busy");
    try { await api("/v1/demo/sample-data", { method: "POST", expectedOrganization: organizationId }); setState("done"); }
    catch (err) { setState((err as Error).message); }
  }
  return <li><Link href="#" onClick={event => { event.preventDefault(); if (!state) void add(); }}>
    <Icon name="layers" size={17} />{state === "busy" ? "Adding sample data…" : state === "done" ? "Sample data added" : state || "Add labelled sample data"}</Link></li>;
}

export function You({ session, org, advanced, demo }: {
  session: Session; org: Organization | null; advanced: readonly NavItem[]; demo: boolean;
}) {
  const organizationId = session.active_organization_id || "";
  const permissions = org?.permissions || [];
  const connections = useLoad<{ connections: ConnectionRow[] }>(permissions.includes("connections:read") ? "/v1/connections" : null, organizationId);
  const [open, setOpen] = useState(false);
  const name = session.user.display_name || session.user.email;
  const live = (connections.data?.connections || []).filter(item => item.status === "connected");
  return <div className="g-stack">
    <h1 className="sr-only">You</h1>
    <section className="g-card g-profile">
      <span className="g-avatar">{initials(name)}</span>
      <div><strong>{name}</strong><span>{[org?.name, org?.country].filter(Boolean).join(" · ")}</span></div>
    </section>
    <section className="g-card" aria-label="Connections">
      <span className="g-label">Connections</span>
      {connections.error && <p className="g-muted" role="alert">{connections.error}</p>}
      {!connections.data && !connections.error && <p className="g-muted" role="status">Checking connections…</p>}
      <ul className="g-rows">
        {live.map(item => {
          const [icon, kind] = SERVICE_KINDS[item.provider] || ["link", "Service"];
          const label = item.account_display.replace(/ simulator$/i, "");
          return <li key={item.id}>
            <span className="g-tile"><Icon name={icon} size={21} /></span>
            <div><strong>{label}</strong><span>{kind}{item.environment === "simulator" ? " · simulator" : ""}</span></div>
            <span className="g-state"><span className="g-dot" />Connected</span>
          </li>;
        })}
        <li><span className="g-tile"><Icon name="plus" size={21} /></span>
          <div><strong>Add a service</strong><span>One sign-in per service</span></div>
          <Link className="g-link" href="/providers">Browse</Link></li>
      </ul>
    </section>
    <section className="g-card" aria-label="Assistants">
      <span className="g-label">Assistants</span>
      <ul className="g-rows"><li>
        <span className="g-tile"><Icon name="chat" size={21} /></span>
        <div><strong>Any chat assistant</strong><span>Type @gluons to start</span></div>
        <Link className="g-link" href={demo ? "/try" : "/assistant-consent"}>{demo ? "Try it" : "Set up"}</Link>
      </li></ul>
    </section>
    <section className="g-card g-advanced">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
        <div><strong>Advanced settings</strong><span>Rarely needed. Just ask in chat.</span></div>
        <Icon name={open ? "down" : "chevron"} size={18} />
      </button>
      {open && <ul className="g-advanced-list">{advanced.map(([path, label, icon]) => <li key={path}>
        <Link href={path}><Icon name={icon} size={17} />{label}</Link></li>)}
        {org?.role === "owner" && <SampleData organizationId={organizationId} />}</ul>}
    </section>
  </div>;
}
