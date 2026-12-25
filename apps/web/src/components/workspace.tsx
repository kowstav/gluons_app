"use client";

import Link from "next/link";
import { ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api, type Automation } from "@/lib/api";
import Icon from "./icon";
import { postKind, timeAgo } from "./gluons-app";

const human = (value: string) => value.replaceAll("_", " ").replaceAll(".", " ").toLowerCase();

type Notice = {
  id: string; kind: string; severity: string; title: string; body: string; link: string | null; email?: string | null;
  read: boolean; acknowledged: boolean; escalated: boolean; created_at: string; recipient_role?: string | null;
};
type FeedPage = { notifications: Notice[]; next_cursor: string | null };

function formatDate(options: Intl.DateTimeFormatOptions, timeZone?: string | null) {
  try { return new Intl.DateTimeFormat(undefined, { ...options, timeZone: timeZone || undefined }); }
  catch { return new Intl.DateTimeFormat(undefined, options); }
}

function groupByDay(entries: Notice[], timeZone?: string | null) {
  const format = formatDate({ dateStyle: "long" }, timeZone);
  const days = new Map<string, Map<string, Notice[]>>();
  for (const entry of entries) {
    const date = format.format(new Date(entry.created_at));
    const key = JSON.stringify([entry.kind, entry.title, entry.severity]);
    const groups = days.get(date) || new Map<string, Notice[]>();
    const group = groups.get(key) || [];
    group.push(entry);
    groups.set(key, group);
    days.set(date, groups);
  }
  return days;
}

function Feedback({ error, retry }: { error: string; retry?: () => void }) {
  return error && <div className="error-box" role="alert"><Icon name="alert" size={18} /><span>{error}</span>
    {retry && <button className="text-button" onClick={retry}>Try again</button>}
  </div>;
}

function FeedPost({ entries, canAcknowledge, timeZone, act }: {
  entries: Notice[]; canAcknowledge: boolean; timeZone?: string | null;
  act: (entry: Notice, action: "read" | "acknowledge") => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [index, setIndex] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const newest = entries[0];
  const slide = Math.min(index, entries.length - 1);
  const current = entries[slide];
  const needsAction = entries.some(item => item.severity === "action" && !item.acknowledged);
  const unread = entries.filter(item => !item.read).length;
  const tone = needsAction ? "action" : ["warning", "error", "critical"].includes(newest.severity) ? "notice" : "regular";
  const time = formatDate({ timeStyle: "short" }, timeZone);
  const link = current.link && /^\/(?!\/)[^\\\s]*$/.test(current.link) ? current.link : null;

  async function handle(action: "read" | "acknowledge") {
    setBusy(true);
    setError("");
    try { await act(current, action); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  function changeSlide(next: number) {
    setIndex(next);
    setError("");
  }

  const [kindIcon, category] = postKind(newest.kind);
  const decide = canAcknowledge && current.severity === "action" && !current.acknowledged;
  return <article className={`feed-post feed-post--${tone}`}>
    <h3><button type="button" className="feed-post-button" aria-expanded={open}
      aria-controls={`feed-detail-${newest.id}`} onClick={() => setOpen(!open)}>
      <span className="feed-post-icon"><Icon name={needsAction ? "reply" : kindIcon} size={21} /></span>
      <span className="feed-post-heading">
        <span className="feed-post-title">{newest.title}</span>
        <span className="feed-post-meta">{needsAction && <span className="feed-needs-you">Needs you</span>}<span>{category}</span>
          <time dateTime={newest.created_at} title={time.format(new Date(newest.created_at))}>{timeAgo(newest.created_at)}</time>
          {unread > 0 && <span>{unread} unread</span>}
        </span>
      </span>
      {entries.length > 1 && <span className="feed-count" aria-label={`${entries.length} notifications`}>×{entries.length}</span>}
      <Icon name={open ? "down" : "chevron"} size={16} />
    </button></h3>
    {!open && newest.body && <p className="feed-post-body">{newest.body}</p>}
    <div id={`feed-detail-${newest.id}`} className="feed-post-detail" hidden={!open}>
      {entries.length > 1 && <div className="feed-carousel">
        <button className="button secondary compact" disabled={slide === 0 || busy} aria-label="Previous notification"
          onClick={() => changeSlide(slide - 1)}>←</button>
        <span aria-live="polite">{slide + 1} of {entries.length} · {time.format(new Date(current.created_at))}</span>
        <button className="button secondary compact" disabled={slide >= entries.length - 1 || busy}
          aria-label="Next notification" onClick={() => changeSlide(slide + 1)}>→</button>
      </div>}
      {current.body && <p className="feed-full-body">{current.body}</p>}
      <div className="feed-post-meta">{current.acknowledged && <span>Acknowledged</span>}
        {current.escalated && <span>Escalated</span>}{current.recipient_role && <span>For {human(current.recipient_role)}</span>}
        {current.email === "grouped" && <span>No separate email, because many came at once</span>}
        {current.email === "not_sent" && <span>No email went out. Check the addresses in Team &amp; security.</span>}
      </div>
      <div className="button-row">
        {link && <Link href={link} className="button secondary compact">Open related item<Icon name="arrow" size={14} /></Link>}
        {!current.read && !decide && <button className="button secondary compact" disabled={busy} onClick={() => void handle("read")}>Mark as read</button>}
      </div>
    </div>
    <Feedback error={error} />
    {decide && <div className="feed-decision">
      <button className="button primary" disabled={busy} onClick={() => void handle("acknowledge")}>Acknowledge</button>
      {!current.read
        ? <button className="button secondary" disabled={busy} onClick={() => void handle("read")}>Not now</button>
        : link && <Link href={link} className="button secondary">Review</Link>}
    </div>}
    {current.acknowledged && current.severity === "action" && <p className="feed-outcome"><Icon name="check" size={15} />You acknowledged this.</p>}
  </article>;
}

export function Feed({ organizationId, timeZone, canAcknowledge }: {
  organizationId: string; timeZone?: string | null; canAcknowledge: boolean;
}) {
  const [entries, setEntries] = useState<Notice[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const requestSeq = useRef(0);
  const abortController = useRef<AbortController | null>(null);
  const activeOrg = useRef(organizationId);
  activeOrg.current = organizationId;
  const load = useCallback(async (before?: string) => {
    const seq = ++requestSeq.current;
    abortController.current?.abort();
    const controller = new AbortController();
    abortController.current = controller;
    setLoading(true);
    setError("");
    try {
      const query = before ? `?before=${encodeURIComponent(before)}` : "";
      const page = await api<FeedPage>(`/v1/notifications${query}`, { expectedOrganization: organizationId, signal: controller.signal });
      if (seq !== requestSeq.current) return;
      setEntries(existing => {
        if (!before) return page.notifications;
        const seen = new Set(existing.map(entry => entry.id));
        return [...existing, ...page.notifications.filter(entry => !seen.has(entry.id))];
      });
      setCursor(page.next_cursor);
    } catch (err) {
      if (seq !== requestSeq.current || (err instanceof DOMException && err.name === "AbortError")) return;
      setError((err as Error).message);
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [organizationId]);
  useEffect(() => {
    setEntries([]);
    setCursor(null);
    setError("");
    void load();
    return () => {
      requestSeq.current++;
      abortController.current?.abort();
    };
  }, [load]);

  async function act(entry: Notice, action: "read" | "acknowledge") {
    await api(`/v1/notifications/${encodeURIComponent(entry.id)}/${action}`,
      { method: "POST", expectedOrganization: organizationId });
    if (activeOrg.current !== organizationId) return;
    setEntries(existing => existing.map(item => item.id !== entry.id ? item
      : { ...item, read: action === "read" || item.read, acknowledged: action === "acknowledge" || item.acknowledged }));
  }

  const days = groupByDay(entries.filter(entry => !unreadOnly || !entry.read), timeZone);
  return <div className="workspace-stream">
    <header className="stream-heading"><div><h1>Feed</h1><p>Updates and decisions from your business.</p></div>
      <button className="stream-icon-button" aria-label="Refresh feed" disabled={loading} onClick={() => void load()}>
        <Icon name="refresh" size={19} />
      </button>
    </header>
    <div className="stream-filters" aria-label="Filter notifications">
      <button aria-pressed={!unreadOnly} onClick={() => setUnreadOnly(false)}>All updates</button>
      <button aria-pressed={unreadOnly} onClick={() => setUnreadOnly(true)}>Unread</button>
    </div>
    <Feedback error={error} retry={() => void load()} />
    {loading && !entries.length && <p className="stream-status" role="status">Loading updates…</p>}
    {!loading && !error && !days.size && <div className="stream-empty">
      <span className="feed-post-icon"><Icon name="bell" size={23} /></span>
      <h2>{unreadOnly ? "No unread updates" : "Your feed is quiet"}</h2>
      <p>{unreadOnly && cursor ? "Load older updates to check the rest of your history." : "Approvals, alerts and workflow updates appear here."}</p>
      {!unreadOnly && <Link href="/assistant" className="button secondary">Connect an assistant<Icon name="arrow" size={15} /></Link>}
    </div>}
    {[...days].map(([day, groups]) => <section className="feed-day" key={day} aria-label={day}>
      <h2>{day}</h2>
      {[...groups].map(([key, items]) => <FeedPost key={key} entries={items} canAcknowledge={canAcknowledge} timeZone={timeZone} act={act} />)}
    </section>)}
    {cursor && <button className="button secondary stream-more" disabled={loading} onClick={() => void load(cursor)}>
      {loading ? "Loading…" : "Load older updates"}
    </button>}
  </div>;
}

function useWorkspaceResource<T>(path: string | null, organizationId: string, refresh = false) {
  const [loaded, setLoaded] = useState<{ path: string; data: T } | null>(null);
  const [error, setError] = useState("");
  const request = useRef(0);
  const load = useCallback(async () => {
    if (!path) return;
    const id = ++request.current;
    setError("");
    try {
      const data = await api<T>(path, { expectedOrganization: organizationId });
      if (id === request.current) setLoaded({ path, data });
    } catch (err) { if (id === request.current) setError((err as Error).message); }
  }, [path, organizationId]);
  useEffect(() => {
    void load();
    const timer = refresh ? setInterval(() => { if (!document.hidden) void load(); }, 15000) : null;
    return () => { if (timer) clearInterval(timer); request.current++; };
  }, [load, refresh]);
  return { data: loaded?.path === path ? loaded.data : null, error, load };
}

type LaunchPlan = { id: string; goal: string; stage: string; branch_status: string | null; version: number; state: { started?: boolean } };
type Activity = { id: string; name: string; status: string; mode: string; version: number; href: string; endpoint: string; canStop: boolean };
const visibleStatuses = new Set(["active", "waiting_external", "reconciliation_required", "trial_replay", "trial_shadow", "cancel_requested"]);

export function Live({ organizationId, permissions = [], summary }: { organizationId: string; permissions?: string[]; summary?: ReactNode }) {
  const can = (permission: string) => permissions.includes(permission);
  const automations = useWorkspaceResource<{ automations: Automation[] }>(can("automations:read") ? "/v1/automations" : null, organizationId, true);
  const plans = useWorkspaceResource<{ plans: LaunchPlan[] }>(can("launch:read") ? "/v1/business-launch/plans" : null, organizationId, true);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [filter, setFilter] = useState<string | null>(null);
  const automationItems = (automations.data?.automations || []).filter(task => visibleStatuses.has(task.status)).map(task => ({
    id: task.id, name: task.name, version: task.version, status: task.status, mode: human(task.mode),
    href: `/tasks/${task.id}`, endpoint: `/v1/automations/${task.id}/pause`,
    canStop: can("tasks:control") && task.status !== "cancel_requested",
  }));
  const launchItems = (plans.data?.plans || []).filter(plan => plan.state.started && !["PAUSED", "CANCELLED"].includes(plan.branch_status || "")).map(plan => ({
    id: plan.id, name: plan.goal, version: plan.version, status: plan.branch_status || plan.stage, mode: "Launch plan",
    href: `/business-launch/plans/${plan.id}`, endpoint: `/v1/business-launch/plans/${plan.id}/pause`, canStop: can("launch:write"),
  }));
  const trial = (item: Activity) => item.status.startsWith("trial_");
  const groups = [
    { label: "Automations", items: automationItems.filter(item => !trial(item)) },
    { label: "Trials", items: automationItems.filter(trial) },
    { label: "Launch plans in progress", items: launchItems },
  ].filter(group => group.items.length);
  const loading = (can("automations:read") && !automations.data && !automations.error)
    || (can("launch:read") && !plans.data && !plans.error);

  async function stop(item: Activity) {
    setNotice("");
    setError("");
    setBusy(item.id);
    try {
      const result = await api<{ disclosure: string }>(item.endpoint, {
        method: "POST", body: { expected_version: item.version }, expectedOrganization: organizationId,
      });
      setNotice(`${item.name} paused. ${result.disclosure}`);
    } catch (err) { setError((err as Error).message); }
    finally { await Promise.all([automations.load(), plans.load()]); setBusy(null); }
  }

  return <div className="workspace-stream report-workspace">
    <header className="stream-heading"><div><h1>Live</h1><p>See what’s running and stop new work when you need to.</p></div></header>
    {summary}
    {groups.length > 0 && <h2 className="g-section-title">Running now</h2>}
    {groups.length > 0 && <div className="stream-filters" aria-label="Filter active work">
      <button aria-pressed={filter === null} onClick={() => setFilter(null)}>All work · {groups.reduce((total, group) => total + group.items.length, 0)}</button>
      {groups.map(group => <button key={group.label} aria-pressed={filter === group.label}
        onClick={() => setFilter(group.label)}>{group.label} · {group.items.length}</button>)}
    </div>}
    <Feedback error={error} /><Feedback error={automations.error} retry={() => void automations.load()} />
    <Feedback error={plans.error} retry={() => void plans.load()} />
    {notice && <div className="success-box" role="status">{notice}</div>}
    {loading && <p className="stream-status" role="status">Checking active work…</p>}
    {!loading && !automations.error && !plans.error && !groups.length && <div className="stream-empty">
      <span className="feed-post-icon"><Icon name="pulse" size={23} /></span>
      <h2>No work running</h2><p>Active automations, trials and launch plans will appear here.</p>
      {can("automations:read") && <Link className="button secondary" href="/automations">View automation drafts</Link>}
    </div>}
    {groups.filter(group => !filter || filter === group.label).map(group => <section key={group.label} className="feed-day">
      <h2>{group.label}</h2>
      {group.items.map(item => <article className="live-post" key={item.id}>
        <span className="feed-post-icon"><Icon name={trial(item) ? "spark" : "pulse"} size={21} /></span>
        <div className="live-post-info">
          <Link href={item.href} className="feed-post-title">{item.name}</Link>
          <p className="feed-post-meta"><span>{human(item.status)}</span><span>{item.mode}</span></p>
        </div>
        {item.canStop && <button className="button danger-outline compact" disabled={busy !== null}
          aria-label={`Stop new work for ${item.name}`} onClick={() => void stop(item)}>
          <Icon name="stop" size={14} />{busy === item.id ? "Pausing…" : "Stop new work"}
        </button>}
      </article>)}
    </section>)}
    {filter && groups.length > 0 && !groups.some(group => group.label === filter) &&
      <p className="stream-status">This group is clear. <button className="text-button" onClick={() => setFilter(null)}>View all work</button></p>}
  </div>;
}

type Report = {
  period_start: string; run_counts: Record<string, number>; daily_runs_utc?: Record<string, number>;
  verified_actions_by_environment: Record<string, number>; denominators: { runs: number; verified_actions: number };
  pending_approvals: number;
};

function RunTrend({ report }: { report: Report }) {
  const [selected, setSelected] = useState("");
  const start = new Date(report.period_start);
  start.setUTCHours(0, 0, 0, 0);
  const days = [];
  for (const current = new Date(start); current <= new Date(); current.setUTCDate(current.getUTCDate() + 1)) {
    const key = current.toISOString().slice(0, 10);
    const label = current.toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
    days.push({ key, label, count: report.daily_runs_utc?.[key] || 0 });
  }
  const peak = Math.max(1, ...days.map(day => day.count));
  const active = days.find(day => day.key === selected) || days.at(-1);
  return <section className="insight-card" aria-label="Run activity">
    <h2>Run activity</h2>
    <p className="insight-summary">{report.denominators.runs.toLocaleString()} recorded runs · UTC dates</p>
    {report.denominators.runs > 0 && report.daily_runs_utc ? <>
      <div className="run-chart" aria-label="Runs by day">
        {days.map(day => <button key={day.key} className="run-column" type="button"
          aria-label={`${day.label}: ${day.count} runs`} title={`${day.label}: ${day.count} runs`}
          aria-pressed={active?.key === day.key} onClick={() => setSelected(day.key)}>
          <span style={{ height: `${day.count / peak * 100}%` }} />
        </button>)}
      </div>
      <div className="run-chart-labels"><span>{days[0]?.label}</span>
        <span aria-live="polite">{active?.label} · {active?.count} runs</span><span>{days.at(-1)?.label}</span></div>
    </> : <p className="stream-status">{report.denominators.runs ? "Daily counts are unavailable." : "No runs in this period."}</p>}
  </section>;
}

function Breakdown({ counts }: { counts: Record<string, number> }) {
  const entries = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  const maximum = Math.max(1, ...entries.map(([, value]) => value));
  return entries.length ? <ul className="metric-list">{entries.map(([name, count]) => <li key={name}>
    <div><span>{human(name)}</span><strong>{count.toLocaleString()}</strong></div>
    <span className="metric-track" aria-hidden="true"><span style={{ width: `${count / maximum * 100}%` }} /></span>
  </li>)}</ul> : <p className="stream-status">No records in this period.</p>;
}

export function Insights({ organizationId }: { organizationId: string }) {
  const [days, setDays] = useState(30);
  const { data, error, load } = useWorkspaceResource<Report>(`/v1/reports/operational?period_days=${days}`, organizationId);
  return <div className="workspace-stream report-workspace">
    <header className="stream-heading"><div><h1>Insights</h1><p>Progress from recorded runs and verified actions.</p></div>
      <select className="insight-period" aria-label="Report period" value={days} onChange={event => setDays(Number(event.target.value))}>
        <option value={7}>Last 7 days</option><option value={30}>Last 30 days</option><option value={90}>Last 90 days</option>
      </select>
    </header>
    <Feedback error={error} retry={() => void load()} />
    {!data && !error && <p className="stream-status" role="status">Loading insights…</p>}
    {data && !error && <>
      <dl className="report-summary">
        <div><dt>Recorded runs</dt><dd>{data.denominators.runs.toLocaleString()}</dd></div>
        <div><dt>Completed runs</dt><dd>{(data.run_counts.completed || 0).toLocaleString()}</dd></div>
        <div><dt>Verified actions</dt><dd>{data.denominators.verified_actions.toLocaleString()}</dd></div>
      </dl>
      <RunTrend key={data.period_start} report={data} />
      <section className="insight-card"><h2>How work moves through Gluons</h2>
        <ol className="insight-flow">
          <li><Icon name="play" /><div><strong>Runs recorded</strong><span>{data.denominators.runs.toLocaleString()} in this period</span></div></li>
          <li><Icon name="shield" /><div><strong>Owner review</strong><span>{data.pending_approvals.toLocaleString()} approvals pending now</span></div></li>
          <li><Icon name="check" /><div><strong>Verified actions</strong><span>{data.denominators.verified_actions.toLocaleString()} in this period</span></div></li>
        </ol>
      </section>
      <div className="report-breakdown">
        <section className="insight-card"><h2>Run status</h2><Breakdown counts={data.run_counts} /></section>
        <section className="insight-card"><h2>Verified actions by environment</h2>
          <Breakdown counts={data.verified_actions_by_environment} />
        </section>
      </div>
    </>}
  </div>;
}
