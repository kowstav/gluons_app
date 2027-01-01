"use client";

import Link from "next/link";
import { ReactNode, useCallback, useEffect, useState } from "react";
import { api, type Automation, type Organization, type Session } from "@/lib/api";
import Icon, { GMark } from "./icon";
import { money, StoreCard, useStorePreview } from "./storefront";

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

type Sales = { currency: string; total: string; orders: number; daily_utc: Record<string, string>; sample: boolean };
type Report = { denominators: { runs: number }; pending_approvals: number; sales: Sales | null };
type Notice = { id: string; kind: string; severity: string; title: string; created_at: string; acknowledged: boolean };
// Business types whose plan comes with a store preview. The API answers 404 for the others.
const SHOWS_A_STORE = new Set(["print_on_demand_merch", "clothing_streetwear_brand"]);
type ConnectionRow = { id: string; provider: string; account_display: string; status: string; environment: string };

/** Seven bars, one per day, with today last. Drawn only when there is something to compare. */
function Week({ values, label }: { values: { day: string; amount: number }[]; label: string }) {
  const peak = Math.max(...values.map(value => value.amount));
  if (peak <= 0) return null;
  return <div className="g-week" role="img" aria-label={label}>{values.map((value, index) =>
    <span key={value.day} className={index === values.length - 1 ? "g-week-day g-week-day--today" : "g-week-day"}>
      <i style={{ height: `${Math.max(value.amount ? 8 : 3, (value.amount / peak) * 100)}%` }} />
      <em>{new Date(`${value.day}T12:00:00Z`).toLocaleDateString(undefined, { weekday: "narrow", timeZone: "UTC" })}</em>
    </span>)}</div>;
}

/** Top of Live: this week's sales, the one thing that needs the owner, and the shop. */
export function LiveSummary({ organizationId, permissions, working }: { organizationId: string; permissions: string[]; working: number }) {
  const can = (permission: string) => permissions.includes(permission);
  const report = useLoad<Report>(can("reports:read") ? "/v1/reports/operational?period_days=7" : null, organizationId);
  const feed = useLoad<{ notifications: Notice[] }>("/v1/notifications", organizationId);
  const plans = useLoad<{ plans: { id: string; branch_status: string | null; state: { archetype?: { id: string } } }[] }>(can("launch:read") ? "/v1/business-launch/plans" : null, organizationId);
  const open = (plans.data?.plans || []).find(plan => plan.branch_status !== "CANCELLED" && SHOWS_A_STORE.has(plan.state.archetype?.id || ""));
  const { shop } = useStorePreview(open?.id || null, organizationId);
  const sales = report.data?.sales;
  const days = Array.from({ length: 7 }, (_, index) => {
    const day = new Date(Date.now() - (6 - index) * 86400000).toISOString().slice(0, 10);
    return { day, amount: Number(sales?.daily_utc[day] || 0) };
  });
  const waiting = (feed.data?.notifications || []).filter(item => item.severity === "action" && !item.acknowledged);
  const approvals = report.data?.pending_approvals || 0;
  return <div className="g-stack">
    <section className="g-card g-kpi" aria-label="This week">
      <span className="g-label">{sales ? "Sales this week" : "This week"}{sales?.sample && <em className="g-sample">Demo data</em>}</span>
      <strong className="g-kpi-number">{sales ? money(sales.total, sales.currency) : working}</strong>
      <span className="g-kpi-caption">{sales ? `${sales.orders} ${sales.orders === 1 ? "order" : "orders"}`
        : `${working === 1 ? "automation" : "automations"} at work. Sales appear with your first order.`}</span>
      {sales && <Week values={days} label={`Sales each day: ${days.map(day => money(day.amount, sales.currency)).join(", ")}`} />}
    </section>
    {(waiting.length > 0 || approvals > 0) && <Link className="g-card g-needs" href={waiting.length ? "/" : "/approvals"}>
      <span><strong>{waiting[0]?.title || `${approvals} ${approvals === 1 ? "action is" : "actions are"} waiting for your approval`}</strong>
        <span>{waiting.length + approvals > 1 ? `${waiting.length + approvals} things need you` : "Needs you"}</span></span>
      <Icon name="chevron" size={18} />
    </Link>}
    {shop && <StoreCard shop={shop} />}
  </div>;
}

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

/** Page 3: who you are, what is connected, and where advanced settings live. */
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
        <div><strong>ChatGPT, Claude and Gemini</strong><span>Type @gluons to start</span></div>
        <Link className="g-link" href="/add-to-chat">Set up</Link>
      </li>
        {demo && <li><span className="g-tile"><Icon name="spark" size={21} /></span>
          <div><strong>Practice chat</strong><span>See it work before you add it</span></div>
          <Link className="g-link" href="/try">Try it</Link></li>}
      </ul>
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
