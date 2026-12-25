"use client";

import Link from "next/link";
import { signInWithPasskey, signPolicyWithPasskey } from "@/lib/passkeys";
import PasskeySettings from "./passkey-settings";
import { usePathname, useRouter } from "next/navigation";
import { FormEvent, ReactNode, useCallback, useEffect, useState } from "react";
import { api, ApiError, Approval, AuditEvent, Automation, Organization, Row, Session, Skill, Spending } from "@/lib/api";
import Icon, { Brand } from "./icon";
import SetupRoom from "./setup-room";
import GmailIntakeReview from "./gmail-intake-review";
import GmailSetup from "./gmail-setup";
import { Feed, Insights, Live } from "./workspace";
import { AppShell, LiveSummary, You, useDemoMode, useDemoStatus } from "./gluons-app";
import ChatDemo from "./chat-demo";
import { OrderReview } from "./order-review";
import { PilotReport } from "./pilot-report";
import { RetryJob, UnsettledActions } from "./recovery";
import { Discover } from "./discover";
import { Blueprint, BlueprintList, BlueprintSetup } from "./blueprint";
import { ProviderDetail, Providers } from "./providers";
import { KEYED_PROVIDERS, KeyConnectHandoff, KeyConnectStart } from "./key-connect";
import { AnomalyPanel, AssistedSetup, BusinessLaunch, ChannelOperations, ChannelRecords, ConnectionNotice, DataRights, NativeAssistant, ProviderConnect, ShopifyClaim, TrialEvidence } from "./operations";

const primaryNav = [["/live", "Live", "pulse"], ["/", "Feed", "feed"], ["/profile", "You", "user"]] as const;
const advancedNav = [
  ["/insights", "Insights", "chart"], ["/automations", "Automations", "layers"], ["/explore", "Explore skills", "grid"],
  ["/approvals", "Approval inbox", "shield"], ["/incidents", "Problems to settle", "alert"], ["/activity", "Activity", "clock"], ["/connections", "Connections", "link"],
  ["/knowledge", "Business knowledge", "box"], ["/costs", "Costs & insights", "chart"], ["/security", "Team & security", "team"],
  ["/discover", "Plan a business", "spark"], ["/blueprint", "Business blueprints", "layers"], ["/providers", "Providers", "link"], ["/business-launch", "Business launch", "box"], ["/business-setup", "Business setup", "link"], ["/channels", "Business channels", "link"], ["/assistant", "Gluons assistant", "spark"], ["/assisted-setup", "Assisted setup", "team"], ["/data", "Your data", "shield"],
] as const;
const human = (text: unknown) => String(text ?? "—").replaceAll("_", " ").replaceAll(".", " · ");
const date = (text: unknown) => text ? new Date(String(text)).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "—";
const money = (value: unknown) => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 4 }).format(Number(value || 0));
const json = (value: unknown) => JSON.stringify(value, null, 2);

function Badge({ children, status = "" }: { children: ReactNode; status?: string }) { return <span className={`badge ${["active", "verified", "connected", "completed", "live_verified"].includes(status) ? "green" : ["failed", "cancelled", "denied", "needs_reauth", "needs_reconnect"].includes(status) ? "red" : ["pending", "waiting_approval", "shadow", "trial_shadow", "reconciliation_required"].includes(status) ? "amber" : "neutral"}`}><span />{children}</span>; }
function ErrorBox({ error, retry }: { error: string | null; retry?: () => void }) { if (!error) return null; return <div className="error-box" role="alert"><Icon name="alert" /><span>{error}</span>{retry && <button className="text-button" onClick={retry}>Try again</button>}</div>; }
function Empty({ icon = "layers", title, children, action }: { icon?: string; title: string; children: ReactNode; action?: ReactNode }) { return <div className="empty-state"><span className="empty-icon"><Icon name={icon} size={26} /></span><h3>{title}</h3><p>{children}</p>{action}</div>; }
function Panel({ title, meta, children, className = "" }: { title?: string; meta?: ReactNode; children: ReactNode; className?: string }) { return <section className={`panel ${className}`}>{title && <div className="panel-heading"><h2>{title}</h2>{meta}</div>}{children}</section>; }
function Loading() { return <div className="loading" role="status"><span className="spinner" />Loading your workspace…</div>; }
function useResource<T>(path: string) {
  const [data, setData] = useState<T | null>(null); const [error, setError] = useState<string | null>(null); const [loading, setLoading] = useState(true);
  const load = useCallback(async () => { setLoading(true); setError(null); try { setData(await api<T>(path)); } catch (e) { setError((e as Error).message); } finally { setLoading(false); } }, [path]);
  useEffect(() => { void load(); }, [load]);
  return { data, error, loading, load };
}
function PageTitle({ eyebrow, title, description, action }: { eyebrow?: string; title: string; description: string; action?: ReactNode }) { return <div className="page-title"><div><div className="eyebrow">{eyebrow || "YOUR WORKSPACE"}</div><h1>{title}</h1><p>{description}</p></div>{action}</div>; }
function JsonView({ value }: { value: unknown }) { return <pre className="json-view">{json(value)}</pre>; }

export default function Console() {
  const pathname = usePathname(); const router = useRouter();
  const [session, setSession] = useState<Session | null>(null); const [org, setOrg] = useState<Organization | null>(null);
  const [loading, setLoading] = useState(true); const [error, setError] = useState<string | null>(null);
  const demo = useDemoStatus();
  const loadSession = useCallback(async () => {
    setError(null);
    try {
      const value = await api<Session>("/v1/auth/session");
      setSession(value);
      if (value.active_organization_id && !value.mfa_pending) {
        try {
          setOrg(await api<Organization>("/v1/organizations/current"));
        } catch (e) {
          setOrg(null);
          if (!(e instanceof ApiError && e.status === 403 && e.code === "SECOND_FACTOR_REQUIRED")) throw e;
        }
      } else {
        setOrg(null);
      }
    }
    catch (e) { setSession(null); setOrg(null); if (!(e instanceof ApiError && e.status === 401)) setError((e as Error).message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void loadSession(); }, [loadSession]);
  const authPage = ["/login", "/register", "/verify-email", "/reset-password", "/forgot-password"].includes(pathname);
  if (loading) return <main className="startup"><Brand /><Loading /></main>;
  if (!session || authPage || session.mfa_pending) return <Auth path={session?.mfa_pending ? "/mfa" : pathname} initialError={error} onSignedIn={async () => { await loadSession(); if (authPage || pathname === "/mfa") router.push("/"); }} />;
  if (!session.active_organization_id || pathname === "/org/select") return <OrganizationSelect session={session} onDone={async () => { await loadSession(); if (pathname === "/org/select") router.push("/"); }} />;
  if (pathname === "/connect/erpnext") return <ErpnextSetupStart organizationId={session.active_organization_id} organizationName={org?.name || ""} canAuthorize={org?.role === "owner"} />;
  const erpSetup = /^\/connect\/erpnext\/(cns_[a-f0-9]{24})$/.exec(pathname)?.[1];
  if (erpSetup) return <ErpnextHandoff key={`${erpSetup}:${session.active_organization_id}`} id={erpSetup} organizationId={session.active_organization_id} organizationName={org?.name || ""} canAuthorize={org?.role === "owner"} />;
  const keyedStart = /^\/connect\/([a-z_]{2,40})$/.exec(pathname)?.[1];
  if (keyedStart && KEYED_PROVIDERS.has(keyedStart)) return <KeyConnectStart key={`${keyedStart}:${session.active_organization_id}`} provider={keyedStart}
    organizationId={session.active_organization_id} organizationName={org?.name || ""} canAuthorize={org?.role === "owner"} />;
  const keyedSetup = /^\/connect\/([a-z_]{2,40})\/(cns_[a-f0-9]{24})$/.exec(pathname);
  if (keyedSetup && KEYED_PROVIDERS.has(keyedSetup[1])) return <KeyConnectHandoff key={`${keyedSetup[2]}:${session.active_organization_id}`}
    provider={keyedSetup[1]} id={keyedSetup[2]} organizationId={session.active_organization_id} organizationName={org?.name || ""}
    canAuthorize={org?.role === "owner"} />;
  const gmailConnection = /^\/connect\/gmail\/(set_[a-f0-9]{24})$/.exec(pathname)?.[1];
  if (gmailConnection) return <GmailSetup key={`${gmailConnection}:${session.active_organization_id}`} id={gmailConnection}
    organizationId={session.active_organization_id} organizationName={org?.name || ""} canAuthorize={org?.role === "owner"} />;
  const gmailSetup = /^\/connect\/gmail-intake\/(set_[a-f0-9]{24})$/.exec(pathname)?.[1];
  if (gmailSetup) return <GmailIntakeReview key={`${gmailSetup}:${session.active_organization_id}`} id={gmailSetup}
    organizationId={session.active_organization_id} organizationName={org?.name || ""}
    canAuthorize={org?.role === "owner" && !!org.permissions?.includes("connections:manage")} />;
  const can = (permission: string) => org?.permissions?.includes(permission) || false;
  if (pathname === "/try") return <ChatDemo organizationId={session.active_organization_id} organizationName={org?.name || ""} ownerName={session.user.display_name} />;
  const activeOrgSummary = org || session.organizations.find(o => o.id === session.active_organization_id) || null;
  const needsOwnerSecondFactor = Boolean(session.owner_second_factor_required && !session.second_factor && activeOrgSummary?.role === "owner");
  const primaryPage = primaryNav.some(([path]) => path === pathname);
  const taskRunId = /^\/(?:tasks|automations)\/[^/]+\/runs\/([^/]+)$/.exec(pathname)?.[1];
  async function signOut() {
    try { await api("/v1/auth/logout", { method: "POST" }); setSession(null); router.push("/login"); }
    catch (err) { setError((err as Error).message); }
  }

  const menu = <>
        <details className="account-menu" key={pathname} onKeyDown={event => {
          if (event.key === "Escape") { event.currentTarget.open = false; event.currentTarget.querySelector("summary")?.focus(); }
        }}>
          <summary className="social-account" aria-label="Workspace menu">
            <span>{org?.name || "Your business"}</span><Icon name="down" size={15} />
          </summary>
          <div className="account-options">
            <button onClick={() => router.push("/org/select")}><Icon name="team" size={17} />Switch business</button>
            <details className="advanced-menu">
              <summary><Icon name="menu" size={17} />Advanced options<Icon name="down" size={14} /></summary>
              <div className="advanced-options">
                {advancedNav.map(([path, label, icon]) => <Link key={path} href={path}
                  aria-current={pathname === path || pathname.startsWith(path + "/") ? "page" : undefined}>
                  <Icon name={icon} size={17} />{label}
                </Link>)}
              </div>
            </details>
            <button onClick={() => void signOut()}><Icon name="logout" size={17} />Sign out</button>
          </div>
        </details>
  </>;
  const banners = <><ErrorBox error={error} />{needsOwnerSecondFactor && <div className="notice-box" role="alert"><Icon name="shield" /><span><strong>Owner second factor required.</strong> Enroll an authenticator (takes effect immediately) or add a passkey and sign in with it to unlock workspace controls. <Link className="text-button" href="/security">Open Account security</Link></span></div>}{org?.emergency_stop_at && <div className="emergency-banner"><Icon name="stop" /><span><strong>Emergency stop is on.</strong> New external actions are blocked for this business.</span>{can("emergency:stop") && <button onClick={async () => { await api("/v1/organizations/current/emergency-stop", { method: "POST", body: { active: false } }); await loadSession(); }}>Release stop</button>}</div>}</>;
  const content = pathname === "/discover" ? <Discover key={session.active_organization_id} organizationId={session.active_organization_id} isOwner={org?.role === "owner" && can("launch:write")} /> : pathname === "/blueprint" ? <BlueprintList key={session.active_organization_id} organizationId={session.active_organization_id} /> : pathname.startsWith("/blueprint/") ? <Blueprint key={`${pathname}:${session.active_organization_id}`} planId={decodeURIComponent(pathname.split("/")[2] || "")} organizationId={session.active_organization_id} can={can} /> : pathname === "/setup" ? <BlueprintSetup key={session.active_organization_id} organizationId={session.active_organization_id} /> : pathname === "/providers" ? <Providers key={session.active_organization_id} organizationId={session.active_organization_id} /> : pathname.startsWith("/providers/") ? <ProviderDetail key={`${pathname}:${session.active_organization_id}`} providerId={decodeURIComponent(pathname.split("/")[2] || "")} organizationId={session.active_organization_id} can={can} /> : pathname.startsWith("/connect/shopify/") ? <ShopifyClaim id={pathname.split("/")[3]} organization={String(org?.name ?? "")} /> : (pathname === "/business-launch" || pathname.startsWith("/business-launch/plans/")) ? <BusinessLaunch key={pathname} can={can} planId={pathname.split("/")[3]} /> : pathname === "/business-setup" ? <SetupRoom key={org?.id || "none"} organizationId={String(org?.id || "")} organizationName={String(org?.name || "")} isOwner={org?.role === "owner" && can("org:manage")} onOrganizationUpdated={loadSession} /> : pathname === "/channels" ? <><ChannelOperations can={can} /><ChannelRecords /></> : pathname === "/data" ? <DataRights can={can} organization={String(org?.name ?? "")} /> : pathname === "/assistant" ? <NativeAssistant /> : (pathname === "/assisted-setup" || pathname === "/assist" || pathname.startsWith("/assist/")) ? <AssistedSetup can={can} /> : pathname === "/" ? <Feed key={session.active_organization_id} organizationId={session.active_organization_id} timeZone={org?.timezone} canAcknowledge={can("alerts:acknowledge")} /> : pathname === "/live" ? <Live key={session.active_organization_id} organizationId={session.active_organization_id} permissions={org?.permissions} summary={<LiveSummary organizationId={session.active_organization_id} permissions={org?.permissions || []} />} /> : pathname === "/profile" ? <You session={session} org={org} advanced={advancedNav} demo={demo} /> : pathname === "/insights" ? (can("reports:read") ? <Insights key={session.active_organization_id} organizationId={session.active_organization_id} /> : <Empty title="Insights access is restricted">Ask your business owner for reports access.</Empty>) : pathname === "/explore" ? <Explore /> : (pathname.startsWith("/explore/") || pathname.startsWith("/skills/")) ? <SkillDetail id={decodeURIComponent(pathname.split("/")[2] || "")} /> : pathname.startsWith("/plans/") ? <PlanDetail id={decodeURIComponent(pathname.split("/")[2] || "")} /> : pathname === "/automations" ? <Automations /> : taskRunId ? <RunDetail id={decodeURIComponent(taskRunId)} /> : (pathname.startsWith("/automations/") || pathname.startsWith("/tasks/")) ? <TaskDetail id={pathname.split("/")[2]} can={can} /> : pathname.startsWith("/pilot/") ? (can("reports:read") ? <PilotReport key={pathname} automationId={decodeURIComponent(pathname.split("/")[2] || "")} organizationId={session.active_organization_id} canJudge={can("approvals:decide")} /> : <Empty title="Reports are restricted">Ask your business owner for reports access.</Empty>) : pathname.startsWith("/runs/") ? <RunDetail id={pathname.split("/")[2]} /> : pathname.startsWith("/trials/") ? <TrialDetail id={decodeURIComponent(pathname.split("/")[2] || "")} can={can} /> : (pathname === "/approvals" || pathname.startsWith("/approvals/")) ? <Approvals can={can} organizationId={session.active_organization_id} focusId={pathname.startsWith("/approvals/") ? decodeURIComponent(pathname.split("/")[2] || "") : undefined} /> : (pathname === "/incidents" || pathname.startsWith("/incidents/")) ? <Incidents can={can} organizationId={session.active_organization_id} focusId={pathname.startsWith("/incidents/") ? decodeURIComponent(pathname.split("/")[2] || "") : undefined} /> : pathname === "/activity" || pathname === "/audit" ? <Activity /> : pathname === "/connections" || pathname.startsWith("/setup/") ? <Connections path={pathname} can={can} /> : pathname === "/knowledge" ? <Knowledge can={can} /> : pathname === "/costs" ? <><Costs org={org} can={can} onUpdate={loadSession} /><AnomalyPanel /></> : pathname === "/security" || pathname.startsWith("/security/") ? <Security session={session} org={activeOrgSummary} can={can} onUpdate={loadSession} /> : pathname === "/assistant-consent" ? <AssistantConsent /> : pathname === "/invite" ? <AcceptInvite onDone={loadSession} /> : <Empty title="This page is unavailable" action={<Link className="button primary" href="/">Back to Feed</Link>}>Choose a page from your workspace navigation.</Empty>;
  if (primaryPage) return <AppShell org={org} pathname={pathname} nav={primaryNav} demo={demo} menu={menu}>{banners}{content}</AppShell>;

  return <div className="social-shell">
    <a href="#main-content" className="skip-link">Skip to content</a>
    <header className="social-header">
      <div className="social-top">
        <Link href="/" aria-label="Gluons home"><Brand /></Link>
        {menu}
      </div>
      <nav className="social-nav" aria-label="Main navigation">
        {primaryNav.map(([path, label, icon]) => <Link key={path} href={path}
          aria-current={path === pathname ? "page" : undefined}><Icon name={icon} size={18} /><span>{label}</span></Link>)}
      </nav>
    </header>
      <main id="main-content" className="advanced-main">{banners}{content}</main>
  </div>;
}

function DemoEntry() {
  const demo = useDemoStatus(); const [busy, setBusy] = useState(false); const [error, setError] = useState("");
  if (!demo) return null;
  async function open() {
    setBusy(true); setError("");
    try {
      await api("/v1/demo/sign-in", { method: "POST" });
      // From an assistant's consent page, stay there so the owner can approve the connection.
      if (window.location.pathname === "/login" || window.location.pathname === "/") window.location.assign("/try"); else window.location.reload();
    }
    catch (e) { setError((e as Error).message); setBusy(false); }
  }
  return <div className="demo-entry"><button type="button" className="button primary wide" disabled={busy} onClick={() => void open()}>
    {busy ? "Opening the demo…" : "Open the Northline Tees demo"}<Icon name="arrow" size={17} /></button>
    <p>A fictional t-shirt brand with offline simulators. Nothing real is contacted.</p>{error && <p role="alert">{error}</p>}</div>;
}

function Auth({ path, initialError, onSignedIn }: { path: string; initialError: string | null; onSignedIn: () => Promise<void> }) {
  const [error, setError] = useState(initialError); const [busy, setBusy] = useState(false); const [notice, setNotice] = useState(""); const [token, setToken] = useState("");
  const [passwordSignIn, setPasswordSignIn] = useState(false);
  const [challenge, setChallenge] = useState<{ email: string; id: string } | null>(null);
  const register = path === "/register", verify = path === "/verify-email", reset = path === "/reset-password", forgot = path === "/forgot-password", mfa = path === "/mfa";
  const signIn = !register && !verify && !reset && !forgot && !mfa;
  const publicDemo = useDemoMode().public && signIn;
  const useEmailCode = signIn && !passwordSignIn;
  useEffect(() => { setToken(new URLSearchParams(window.location.search).get("token") || ""); setNotice(""); setError(initialError); }, [path, initialError]);
  function clearChallenge() { setChallenge(null); setNotice(""); setError(null); }
  async function passkeySignIn() {
    setBusy(true);
    clearChallenge();
    try {
      await signInWithPasskey();
      await onSignedIn();
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function submit(event: FormEvent<HTMLFormElement>) { event.preventDefault(); setBusy(true); setError(null); const fields = Object.fromEntries(new FormData(event.currentTarget));
    try {
      if (useEmailCode) {
        if (challenge) {
          await api("/v1/auth/email-code/verify", { method: "POST", body: { email: challenge.email, challenge_id: challenge.id, code: fields.code } });
          clearChallenge();
          await onSignedIn();
        } else {
          const email = String(fields.email);
          const result = await api<{ challenge_id: string }>("/v1/auth/email-code/request", { method: "POST", body: { email } });
          setChallenge({ email, id: result.challenge_id });
          setNotice("Check your email for an 8-digit code. It expires in 10 minutes.");
        }
      }
      else if (register) { await api("/v1/auth/register", { method: "POST", body: fields }); setNotice("Check your email for a verification link."); }
      else if (verify) { await api("/v1/auth/verify-email", { method: "POST", body: { token } }); setNotice("Your email is verified. You can now sign in."); }
      else if (forgot) { await api("/v1/auth/password-reset/request", { method: "POST", body: fields }); setNotice("If your email is registered, you’ll receive a password reset message."); }
      else if (reset) { await api("/v1/auth/password-reset/confirm", { method: "POST", body: { token, new_password: fields.password } }); setNotice("Password updated. Sign in with your new password."); }
      else if (mfa) { await api("/v1/auth/mfa/verify", { method: "POST", body: fields }); await onSignedIn(); }
      else { await api("/v1/auth/login", { method: "POST", body: fields }); await onSignedIn(); }
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  return <main className="auth-shell"><section className="auth-story"><Brand /><div><div className="eyebrow">BUSINESS AUTOMATION, WITH YOU IN CONTROL</div><h1>Less busywork.<br />More possibility.</h1><p>Put your everyday operations in motion.<br />Keep every decision that matters in your hands.</p><div className="orbit-art" aria-hidden="true"><div className="orbit orbit-one" /><div className="orbit orbit-two" /><span className="orbit-center"><Icon name="spark" size={42} /></span><span className="orbit-node node-one"><Icon name="mail" size={24} /></span><span className="orbit-node node-two"><Icon name="box" size={24} /></span><span className="orbit-node node-three"><Icon name="shield" size={24} /></span><span className="orbit-node node-four"><Icon name="chart" size={24} /></span></div></div><span className="auth-footnote"><Icon name="shield" size={16} /> Independent assistants. One trusted workspace.</span></section><section className="auth-form-wrap"><div className="auth-mobile-brand"><Brand /></div><div className="auth-form"><div className="eyebrow">WELCOME TO GLUONS</div><h2>{register ? "Build a little more freedom." : verify ? "Verify your email." : reset ? "Choose a new password." : forgot ? "Let’s get you back in." : mfa ? "One more check." : "Welcome back."}</h2><p>{register ? "Create your account to start shaping better operations." : verify ? "Confirm your address before connecting a business." : reset || forgot ? "Recover access to your Gluons workspace." : mfa ? "Enter your authenticator code or a recovery code." : "Sign in to Gluons to continue."}</p><ErrorBox error={error} />{notice && <div className="success-box" role="status"><Icon name="check" />{notice}</div>}
      {signIn && <DemoEntry />}
      {publicDemo ? <p className="demo-note">This is the public Gluons demo. Every visitor gets a separate fictional business, and nothing real is contacted.</p> : <form onSubmit={submit}>{register && <label>Your name<input name="display_name" required maxLength={200} autoComplete="name" placeholder="Alex Morgan" /></label>}{!verify && !reset && !mfa && !(useEmailCode && challenge) && <label>Email address<input name="email" type="email" required autoComplete="email" placeholder="you@yourbusiness.com" /></label>}{!verify && !forgot && !mfa && !useEmailCode && <label>Password<input name="password" type="password" required minLength={register || reset ? 12 : undefined} maxLength={200} autoComplete={register || reset ? "new-password" : "current-password"} placeholder={register || reset ? "At least 12 characters" : "Enter your password"} /></label>}{verify && <label>Verification token<input value={token} onChange={e => setToken(e.target.value)} required autoComplete="off" placeholder="Open the link in your verification email" /></label>}{reset && <label>Reset token<input value={token} onChange={e => setToken(e.target.value)} required autoComplete="off" /></label>}{useEmailCode && challenge && <label>Email code<input name="code" inputMode="numeric" pattern="[0-9]{8}" maxLength={8} autoComplete="one-time-code" required /></label>}{mfa && <label>Verification code<input name="code" required autoComplete="one-time-code" placeholder="6-digit code or recovery code" /></label>}{signIn && passwordSignIn && <Link href="/forgot-password" className="forgot-link">Forgot password?</Link>}<button className="button primary wide" disabled={busy}>{busy ? "Please wait…" : register ? "Create your account" : verify ? "Verify email" : reset ? "Update password" : forgot ? "Send recovery link" : mfa ? "Verify and continue" : useEmailCode ? (challenge ? "Verify and sign in" : "Email me a code") : "Sign in"}<Icon name="arrow" size={17} /></button></form>}
      {signIn && <div className="auth-switch">
        {!challenge && <button type="button" className="text-button" disabled={busy} onClick={() => void passkeySignIn()}>Sign in with a passkey</button>}
        {useEmailCode && challenge && <button type="button" className="text-button" disabled={busy} onClick={clearChallenge}>Request another code</button>}
        <button type="button" className="text-button" disabled={busy} onClick={() => { clearChallenge(); setPasswordSignIn(!passwordSignIn); }}>{passwordSignIn ? "Use an email code" : "Use a password"}</button>
      </div>}{register && <p className="auth-switch">Already have an account? <Link href="/login">Sign in</Link></p>}{(verify || reset || forgot) && <Link className="text-button" href="/login">Back to sign in</Link>}<div className="auth-disclosure"><Icon name="shield" size={16} /><span>Your provider accounts stay yours. Connecting a service never grants permission to act.</span></div></div></section></main>;
}

function OrganizationSelect({ session, onDone }: { session: Session; onDone: () => Promise<void> }) {
  const [error, setError] = useState<string | null>(null); const [busy, setBusy] = useState(false);
  return <main className="onboarding-page"><Brand /><div className="onboarding-card"><div className="eyebrow">YOUR BUSINESS, YOUR WORKSPACE</div><h1>{session.organizations.length ? "Choose your business." : "Make room for better work."}</h1><p>Each business has its own connections, people, permissions and budget.</p><ErrorBox error={error} />{session.organizations.map(o => <button className="org-choice" key={o.id} onClick={async () => { try { await api(`/v1/organizations/${o.id}/select`, { method: "POST" }); await onDone(); } catch (e) { setError((e as Error).message); } }}><span className="workspace-avatar">{o.name[0]}</span><span><strong>{o.name}</strong><small>{human(o.role)}</small></span><Icon name="arrow" /></button>)}{session.organizations.length > 0 && <div className="form-divider">or add a business</div>}<form onSubmit={async e => { e.preventDefault(); setBusy(true); setError(null); const fields = Object.fromEntries(new FormData(e.currentTarget)); try { await api("/v1/organizations", { method: "POST", body: { name: fields.name, industry: fields.industry || null, country: fields.country || null } }); await onDone(); } catch (err) { setError((err as Error).message); } finally { setBusy(false); } }}><label>Business name<input name="name" required placeholder="Your business name" maxLength={200} /></label><div className="form-grid"><label>Industry<input name="industry" placeholder="e.g. Food distribution" /></label><label>Country code<input name="country" minLength={2} maxLength={2} placeholder="IN" pattern="[A-Za-z]{2}" /></label></div><button className="button primary wide" disabled={busy}>Create business workspace<Icon name="arrow" size={17} /></button></form></div></main>;
}

function ErpnextSetupStart({ organizationId, organizationName, canAuthorize }: {
  organizationId: string; organizationName: string; canAuthorize: boolean;
}) {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function begin() {
    setBusy(true);
    setError(null);
    try {
      const setup = await api<{ session_id: string }>("/v1/connections/sessions", {
        method: "POST", body: { provider: "erpnext", capabilities: ["read_sales_orders"] },
        expectedOrganization: organizationId,
      });
      if (!/^cns_[a-f0-9]{24}$/.test(setup.session_id)) throw new Error("Gluons did not return a valid setup session.");
      router.replace(`/connect/erpnext/${setup.session_id}`);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return <main className="onboarding-page"><Brand /><div className="onboarding-card">
    <h1>Connect ERPNext</h1>
    <p>Business <strong>{organizationName}</strong></p>
    <ErrorBox error={error} />
    {canAuthorize ? <button className="button primary wide" disabled={busy} onClick={() => void begin()}>
      {busy ? "Starting setup…" : "Start ERPNext setup"}
    </button> : <p>The business owner can complete this connection.</p>}
  </div></main>;
}

function ErpnextHandoff({ id, organizationId, organizationName, canAuthorize }: {
  id: string; organizationId: string; organizationName: string; canAuthorize: boolean;
}) {
  const path = `/v1/connections/sessions/${id}`;
  const { data, error, loading, load } = useResource<{
    status: string; site?: string; environment?: string; connection_id?: string;
    account?: { display: string; status: string; confirmed: boolean };
  }>(path);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(actionPath: string, fields?: FormData) {
    setBusy(true);
    setFailure(null);
    try {
      await api(actionPath, { method: "POST", body: fields && Object.fromEntries(fields), expectedOrganization: organizationId });
      await load();
    } catch (err) {
      setFailure((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <main className="onboarding-page"><Brand /><div className="onboarding-card">
    <h1>Connect ERPNext</h1>
    <p>Business <strong>{organizationName}</strong></p>
    {data?.site && <p>{data.site} · {data.environment}</p>}
    <ErrorBox error={error || failure} retry={error ? load : undefined} />
    {loading && <Loading />}
    {data?.status === "requires_external_authorization" && canAuthorize && !loading && <form onSubmit={event => {
      event.preventDefault();
      void submit(`${path}/erpnext`, new FormData(event.currentTarget));
    }}>
      <p>Use a restricted ERPNext service account. Gluons will check its identity and Sales Order read access.</p>
      <label>API key<input name="api_key" type="password" autoComplete="off" minLength={8} maxLength={128} required /></label>
      <label>API secret<input name="api_secret" type="password" autoComplete="off" minLength={8} maxLength={128} required /></label>
      <button className="button primary wide" disabled={busy}>Verify connection</button>
    </form>}
    {data?.status === "requires_external_authorization" && !canAuthorize && <p>The business owner can complete this connection.</p>}
    {data?.status === "needs_configuration" && <p>Configure the ERPNext site and environment, then start a new setup from the chat.</p>}
    {data && ["expired", "cancelled"].includes(data.status) && <p>Start a new ERPNext setup from the chat.</p>}
    {data?.account?.status === "connected" && !loading && <>
      <p>ERPNext account <strong>{data.account.display}</strong></p>
      {data.account.confirmed ? <p role="status">Account confirmed. Return to your assistant chat to continue.</p> : <>
        <p>Confirm that this is the account you want to use. Workflow approval happens separately.</p>
        {data.connection_id && <button className="button primary wide" disabled={busy || !canAuthorize}
          onClick={() => void submit(`/v1/connections/${data.connection_id}/confirm`)}>Confirm ERPNext account</button>}
      </>}
    </>}
    {data?.account && data.account.status !== "connected" && <p>Start a new setup with the current ERPNext service account.</p>}
  </div></main>;
}

function Stat({ label, value, icon, note, accent }: { label: string; value: string; icon: string; note: string; accent?: boolean }) { return <div className={`stat ${accent ? "stat-accent" : ""}`}><div className="stat-top"><span>{label}</span><Icon name={icon} size={18} /></div><strong>{value}</strong><small>{note}</small></div>; }
function Automations() {
  const { data, error, loading, load } = useResource<{ automations: Automation[] }>("/v1/automations"); const [filter, setFilter] = useState("all"); const rows = (data?.automations || []).filter(a => filter === "all" || a.status === filter || (filter === "trial" && a.status.startsWith("trial_")));
  return <><PageTitle title="Work that keeps moving." description="Persistent workflows, clear controls and a record of every action." action={<Link href="/explore" className="button primary"><Icon name="plus" size={17} />New automation</Link>} /><div className="tabs" role="group" aria-label="Filter automations">{["all", "active", "trial", "paused", "cancelled"].map(s => <button className={filter === s ? "selected" : ""} key={s} onClick={() => setFilter(s)}>{s === "all" ? "All automations" : human(s)}</button>)}</div><ErrorBox error={error} retry={load} /><Panel>{loading ? <Loading /> : rows.length ? <AutomationList rows={rows} /> : <Empty title="No automations here yet" action={<Link href="/explore" className="button primary">Explore skills<Icon name="arrow" size={16} /></Link>}>Find the right skill, review what it needs and start a bounded trial.</Empty>}</Panel></>;
}
function AutomationList({ rows }: { rows: Automation[] }) { return <div className="automation-list">{rows.map(a => <Link className="automation-row" href={`/automations/${a.id}`} key={a.id}><span className="row-icon"><Icon name="layers" /></span><div className="automation-name"><strong>{a.name}</strong><small>{human(a.skill_id)}</small></div><Badge status={a.status}>{human(a.status)}</Badge><span className="mode-label">{human(a.mode)}</span><Icon name="chevron" size={16} /></Link>)}</div>; }

function Explore() {
  const { data, error, loading, load } = useResource<{ skills: Skill[] }>("/v1/skills"); const [query, setQuery] = useState(""); const [industry, setIndustry] = useState("all");
  const rows = (data?.skills || []).filter(s => (industry === "all" || s.industry === industry) && `${s.title} ${s.industry} ${s.outcome}`.toLowerCase().includes(query.toLowerCase()));
  return <><PageTitle eyebrow="EXPERT WORKFLOWS. SHARED CONTROLS." title="Find your next possibility." description="Purpose-built skills for everyday operations. Inspect the capabilities, connections and limits before you start." /><div className="explore-toolbar"><div className="search-input"><Icon name="search" size={19} /><input aria-label="Search skills" placeholder="Search a problem, workflow or industry…" value={query} onChange={e => setQuery(e.target.value)} /></div><select aria-label="Filter industry" value={industry} onChange={e => setIndustry(e.target.value)}><option value="all">All industries</option>{Array.from(new Set(data?.skills.map(s => s.industry))).map(i => <option key={i}>{i}</option>)}</select><span className="subtle">{rows.length} skills</span></div><ErrorBox error={error} retry={load} />{loading ? <Loading /> : <div className="skill-grid">{rows.map((s, i) => <Link href={`/explore/${s.id}`} className="skill-card" key={s.id}><div className="skill-card-top"><span className={`skill-icon tone-${i % 4}`}><Icon name={s.id.includes("order") ? "box" : s.id.includes("voice") ? "pulse" : s.id.includes("account") ? "money" : "layers"} size={23} /></span><span className="risk-label">{s.risk_tier}</span></div><span className="skill-industry">{s.industry}</span><h2>{s.title}</h2><p>{s.outcome || `Expert workflow for ${s.industry.toLowerCase()} operations.`}</p><div className="skill-card-bottom"><Badge>{human(s.capability.status)}</Badge><Icon name="arrow" size={17} /></div></Link>)}</div>}{!loading && !rows.length && <Empty icon="search" title="No matching skills">Try a broader problem or choose another industry.</Empty>}</>;
}

function SkillDetail({ id }: { id: string }) {
  const router = useRouter(); const { data: skill, error, loading, load } = useResource<Skill>(`/v1/skills/${id}`); const [busy, setBusy] = useState(false); const [failure, setFailure] = useState<string | null>(null);
  if (loading) return <Loading />; if (!skill) return <ErrorBox error={error} retry={load} />;
  return <><Link className="back-link" href="/explore">← All skills</Link><PageTitle eyebrow={skill.industry} title={skill.title} description={skill.outcome || "Review the workflow and its requirements."} /><div className="detail-grid"><div><Panel title="What this skill can do"><div className="panel-body"><Badge>{human(skill.capability.status)}</Badge><p className="body-copy">Live readiness depends on verified connections, successful evaluations and your signed action policy.</p><div className="capability-list">{skill.actions?.map(a => <div key={String(a.name)}><Icon name={a.is_write ? "shield" : "check"} size={18} /><span><strong>{human(a.name)}</strong><small>{String(a.description || "Action permissions are checked by the server.")}</small></span><Badge>{a.is_write ? "External action" : "Read only"}</Badge></div>)}</div>{skill.limitations?.length ? <><h3>Known limits</h3><ul className="plain-list">{skill.limitations.map((l, i) => <li key={i}>{l}</li>)}</ul></> : null}</div></Panel><Panel title="Connections and prerequisites"><div className="panel-body">{skill.connectors.map(c => <div className="requirement" key={c.capability}><span className="row-icon"><Icon name="link" /></span><div><strong>{human(c.capability)}</strong><p>{c.purpose}</p><small>{c.providers.join(" · ")}</small></div><Badge>{c.required_for_live ? "Required for live" : "Optional"}</Badge></div>)}{skill.capability.blockers.map((b, i) => <div className="notice-box" key={i}><Icon name="alert" size={17} /><span>{String(b.description || b.requirement || b.name || Object.values(b).join(" · "))}</span></div>)}</div></Panel></div><Panel title="Start with a draft" className="setup-panel"><div className="panel-body"><p className="body-copy">Create a persistent automation. Nothing runs and no provider action is authorized until you start a trial or activate it.</p><ErrorBox error={failure} /><form onSubmit={async e => { e.preventDefault(); setBusy(true); setFailure(null); const fields = Object.fromEntries(new FormData(e.currentTarget)); try { const result = await api<Automation>("/v1/automations", { method: "POST", idempotent: true, body: { skill_id: id, name: fields.name, monthly_budget_usd: fields.budget ? Number(fields.budget) : null, config: {} } }); router.push(`/automations/${result.id}`); } catch (err) { setFailure((err as Error).message); } finally { setBusy(false); } }}><label>Automation name<input name="name" defaultValue={skill.title} maxLength={200} required /></label><label>Monthly budget (USD)<input name="budget" type="number" min="0" step="0.01" placeholder="Optional spending ceiling" /></label><button className="button primary wide" disabled={busy}>{busy ? "Creating…" : "Create draft automation"}<Icon name="arrow" size={17} /></button></form><p className="small-print"><Icon name="shield" size={14} /> Shadow and replay trials perform no external writes.</p></div></Panel></div></>;
}

function TaskDetail({ id, can }: { id: string; can: (p: string) => boolean }) {
  const pathname = usePathname();
  const task = useResource<Automation>(`/v1/automations/${id}`); const runs = useResource<{ runs: Row[] }>(`/v1/automations/${id}/runs`); const evidence = useResource<{ receipts: Row[]; verified_count: number; previews: number }>(`/v1/automations/${id}/evidence`);
  const [error, setError] = useState<string | null>(null); const [notice, setNotice] = useState(""); const [busy, setBusy] = useState(false); const [tab, setTab] = useState(pathname.endsWith("/policy") ? "permissions" : "overview");
  useEffect(() => { if (pathname.endsWith("/policy")) setTab("permissions"); else if (pathname.endsWith("/budget")) setTab("overview"); }, [pathname]);
  const a = task.data;
  useEffect(() => { if (!a || ["cancelled", "completed", "failed_terminal"].includes(a.status)) return; const timer = window.setInterval(() => { void task.load(); void runs.load(); void evidence.load(); }, 3000); return () => window.clearInterval(timer); }, [a?.status, task.load, runs.load, evidence.load]);
  async function command(action: string, body: Row = {}) { if (!a) return; setBusy(true); setError(null); setNotice(""); try { await api(`/v1/automations/${id}/${action}`, { method: "POST", body: { expected_version: a.version, ...body } }); await task.load(); await runs.load(); setNotice(action === "cancel" ? "Cancellation recorded. Already committed external actions remain in the evidence history." : `${human(action)} recorded.`); } catch (e) { setError((e as Error).message); } finally { setBusy(false); } }
  if (task.loading && !a) return <Loading />; if (!a) return <ErrorBox error={task.error} retry={task.load} />;
  return <><Link className="back-link" href="/automations">← All automations</Link><PageTitle title={a.name} description={`${human(a.skill_id)} · Version ${a.version}`} action={<Badge status={a.status}>{human(a.status)}</Badge>} /><ErrorBox error={error || task.error} retry={task.load} />{notice && <div className="success-box" role="status"><Icon name="check" />{notice}</div>}<div className="task-controls"><Badge status={a.mode}>{human(a.mode || "draft")}</Badge><span className="subtle">State is stored independently of your assistant.</span><div className="control-buttons">{["supervised", "live"].includes(a.mode) && can("reports:read") && <Link className="button secondary" href={`/pilot/${id}`}>Pilot report</Link>}{can("trials:write") && ["draft", "configuring", "ready", "awaiting_activation"].includes(a.status) && <button className="button primary" disabled={busy} onClick={() => command("start-trial", { mode: "shadow" })}><Icon name="play" size={16} />Start shadow trial</button>}{can("tasks:control") && !["paused", "cancelled", "completed"].includes(a.status) && <button className="button secondary" disabled={busy} onClick={() => command("pause")}><Icon name="pause" size={16} />Pause</button>}{can("tasks:control") && a.status === "paused" && <button className="button primary" disabled={busy} onClick={() => command("resume")}><Icon name="play" size={16} />Resume</button>}{can("tasks:control") && a.status !== "cancelled" && <button className="button danger-outline" disabled={busy} onClick={() => command("cancel")}><Icon name="stop" size={16} />Cancel automation</button>}</div></div><div className="tabs">{["overview", "runs", "trials", "evidence", "configuration", "permissions"].map(t => <button className={tab === t ? "selected" : ""} key={t} onClick={() => setTab(t)}>{human(t)}</button>)}</div>
    {tab === "overview" && can("billing:manage") && <details className="task-budget" open={pathname.endsWith("/budget") || undefined}>
      <summary>Automation budget</summary>
      <form onSubmit={async event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        setBusy(true); setError(null); setNotice("");
        try {
          await api("/v1/budgets", { method: "POST", body: {
            automation_id: a.id, expected_version: a.version, monthly_budget_usd: Number(form.get("monthly_budget_usd")),
          } });
          await task.load();
          setNotice("Automation budget saved.");
        } catch (err) { setError((err as Error).message); }
        finally { setBusy(false); }
      }}>
        <label>Monthly automation budget (USD)
          <input key={a.monthly_budget_usd} name="monthly_budget_usd" type="number" min="0" step="0.01"
            required defaultValue={a.monthly_budget_usd ?? ""} />
        </label>
        <button className="button primary" disabled={busy}>Save automation budget</button>
      </form>
    </details>}
    {tab === "overview" && <div className="detail-grid"><Panel title="Runtime overview"><div className="panel-body"><dl className="facts"><div><dt>Mode</dt><dd>{human(a.mode)}</dd></div><div><dt>Created</dt><dd>{date(a.created_at)}</dd></div><div><dt>Budget</dt><dd>{a.monthly_budget_usd ? money(a.monthly_budget_usd) : "No automation ceiling configured"}</dd></div><div><dt>Verified external receipts</dt><dd>{evidence.data?.verified_count ?? "—"}</dd></div><div><dt>Task ID</dt><dd className="mono">{a.id}</dd></div></dl><div className="notice-box"><Icon name="shield" size={18} />External writes require a verified provider connection and an owner-signed action policy. Shadow and replay produce previews only.</div></div></Panel><Panel title="Try an input"><div className="panel-body"><p className="body-copy">Submit a manual event to the running trial. The worker processes this input using the skill’s validated workflow.</p><form onSubmit={async e => { e.preventDefault(); const f = new FormData(e.currentTarget); setError(null); try { const payload = JSON.parse(String(f.get("payload"))); await api(`/v1/automations/${id}/events`, { method: "POST", body: { source: "manual", source_event_id: crypto.randomUUID(), payload } }); setNotice("Input queued. Refresh runs after the worker processes it."); await runs.load(); } catch (err) { setError(err instanceof SyntaxError ? "Enter a valid JSON object for this skill’s input." : (err as Error).message); } }}><label>Skill input<textarea name="payload" rows={7} defaultValue={'{\n  "text": "Your test input"\n}'} required spellCheck={false} /></label><button className="button secondary wide" disabled={!can("trials:write")}>Submit trial input<Icon name="arrow" size={16} /></button></form></div></Panel></div>}
    {tab === "runs" && <Panel title="Execution history" meta={<button className="text-button" onClick={runs.load}><Icon name="refresh" size={16} />Refresh</button>}><ErrorBox error={runs.error} />{runs.data?.runs.length ? <div className="table-wrap"><table><thead><tr><th>Run</th><th>Status</th><th>Source / mode</th><th>Recorded cost</th><th>Created</th></tr></thead><tbody>{runs.data.runs.map(r => <tr key={String(r.id)}><td className="mono"><Link className="text-button" href={`/runs/${r.id}`}>{String(r.id)}</Link></td><td><Badge status={String(r.status)}>{human(r.status)}</Badge></td><td>{human(r.source)} · {human(r.mode)}</td><td>{money(r.cost_usd)}</td><td>{date(r.created_at)}</td></tr>)}</tbody></table></div> : <Empty icon="clock" title="No runs recorded">Start a trial and submit an input to see the execution history.</Empty>}</Panel>}
    {tab === "evidence" && <Panel title="External action evidence"><div className="panel-body"><ErrorBox error={evidence.error} />{evidence.data?.receipts.length ? evidence.data.receipts.map(r => <div className="receipt" key={String(r.id)}><div className="inline-between"><strong>{human(r.action)}</strong><Badge status={r.verified ? "verified" : "pending"}>{r.verified ? "Verified by readback" : human(r.status)}</Badge></div><p>{String(r.provider)} · {String(r.environment)} · {human(r.mode)}</p><JsonView value={r} /></div>) : <Empty icon="shield" title="Evidence appears after execution">A provider write is verified only after an independent readback confirms the record.</Empty>}</div></Panel>}
    {tab === "configuration" && <Panel title="Workflow configuration"><div className="panel-body narrow"><ErrorBox error={error} /><form key={a.version} onSubmit={async e => { e.preventDefault(); setError(null); try { const config = JSON.parse(String(new FormData(e.currentTarget).get("config"))); await api(`/v1/automations/${id}`, { method: "PATCH", body: { config, expected_version: a.version } }); setNotice("Configuration saved."); await task.load(); } catch (err) { setError((err as Error).message); } }}><label>Skill configuration<textarea rows={16} name="config" defaultValue={json(a.config)} spellCheck={false} /></label><button className="button primary" disabled={!can("automations:write")}>Save configuration</button></form></div></Panel>}
    {tab === "trials" && <TrialStudio automation={a} can={can} onChange={task.load} />}{tab === "permissions" && <Policies automation={a} can={can} onChange={task.load} />}
  </>;
}

function Policies({ automation, can, onChange }: { automation: Automation; can: (p: string) => boolean; onChange: () => Promise<void> }) {
  const { data, error, load } = useResource<{ policies: Row[] }>(`/v1/automations/${automation.id}/policies`);
  const [failure, setFailure] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [mode, setMode] = useState("supervised");
  const [signingId, setSigningId] = useState<string | null>(null);

  async function signPolicy(p: Row) {
    const path = `/v1/automation-policies/${p.id}`;
    setSigningId(String(p.id));
    setFailure(null);
    try {
      if (p.requires_spending_passkey) await signPolicyWithPasskey(path);
      else await api(`${path}/sign`, { method: "POST" });
      await load();
      await onChange();
      setNotice("Policy signed.");
    } catch (error) {
      setFailure((error as Error).message);
    } finally {
      setSigningId(null);
    }
  }

  async function proposePolicy(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    const fields = new FormData(event.currentTarget);
    const actions = String(fields.get("actions")).split(",").map(value => value.trim()).filter(Boolean);
    const connections = String(fields.get("connections")).split(",").map(value => value.trim()).filter(Boolean);
    const recipient = String(fields.get("recipient") || "").trim();
    const unattended = String(fields.get("unattended") || "").trim();
    const limit = fields.get("limit") ? Math.round(Number(fields.get("limit")) * 100) : null;
    const monthly = fields.get("monthly") ? Math.round(Number(fields.get("monthly")) * 100) : null;
    const expiry = String(fields.get("expires") || "");
    try {
      if (recipient && actions.length !== 1) throw new Error("A recipient restriction requires exactly one action.");
      if (unattended && (!actions.includes(unattended) || !connections.length || !limit || !monthly)) {
        throw new Error("Choose one listed action, name its connection, and enter both spending limits.");
      }
      await api(`/v1/automation-policies?automation_id=${automation.id}`, {
        method: "POST",
        body: {
          mode, allowed_actions: actions, connection_ids: connections,
          resource_filters: recipient ? { [actions[0]]: { allowed_recipients: [recipient] } } : {},
          requires_approval_for: actions.filter(action => action !== unattended),
          auto_limits: unattended ? { [unattended]: { max_amount_minor: limit } } : {},
          per_action_limit_minor: limit, spend_limit_minor_per_month: monthly,
          currency: fields.get("currency"), expires_at: expiry ? new Date(expiry).toISOString() : null,
        },
      });
      await load();
      setNotice("Policy proposed. Review and sign it before activation.");
    } catch (error) {
      setFailure((error as Error).message);
    }
  }

  async function activate(mode: "supervised" | "live") {
    setFailure(null);
    try {
      await api(`/v1/automations/${automation.id}/activate`, {
        method: "POST", body: { mode, expected_version: automation.version },
      });
      await onChange();
      setNotice(`${human(mode)} activation recorded.`);
    } catch (error) {
      setFailure((error as Error).message);
    }
  }

  return <div className="detail-grid">
    <Panel title="Action grants"><div className="panel-body">
      <ErrorBox error={error || failure} />
      {notice && <div className="success-box" role="status">{notice}</div>}
      {data?.policies.length ? data.policies.map(p => <div className="receipt" key={String(p.id)}>
        <div className="inline-between"><strong>Policy {String(p.policy_version)}</strong><Badge status={String(p.status)}>{human(p.status)}</Badge></div>
        <p>{human(p.mode)} · {String(p.currency || "USD")}</p>
        <JsonView value={{ allowed_actions: p.allowed_actions, connection_ids: p.connection_ids, resource_filters: p.resource_filters,
          requires_approval_for: p.requires_approval_for, auto_limits: p.auto_limits, spend_limit_minor_per_month: p.spend_limit_minor_per_month,
          per_action_limit_minor: p.per_action_limit_minor, currency: p.currency, data_disclosures: p.data_disclosures, expires_at: p.expires_at }} />
        <div className="button-row">
          {can("policies:sign") && p.status === "proposed" && <button className="button primary" disabled={signingId !== null} onClick={() => signPolicy(p)}>
            {p.requires_spending_passkey ? "Approve this allowance with a passkey" : "Sign this exact policy"}
          </button>}
          {can("policies:write") && p.status !== "revoked" && <button className="button danger-outline" onClick={async () => {
            try { await api(`/v1/automation-policies/${p.id}/revoke`, { method: "POST" }); await load(); await onChange(); }
            catch (error) { setFailure((error as Error).message); }
          }}>Revoke policy</button>}
        </div>
      </div>) : <Empty icon="shield" title="No action policy signed">Sign a policy to grant this automation permission to act.</Empty>}
    </div></Panel>
    <Panel title="Propose a bounded policy"><div className="panel-body">
      <form onSubmit={proposePolicy}>
        <label>Execution mode<select name="mode" value={mode} onChange={event => setMode(event.target.value)}>
          <option value="supervised">Supervised · approval for every action</option><option value="live">Live · within the signed policy</option>
        </select></label>
        <label>Allowed action names<input name="actions" placeholder="erp.order.create" required /></label>
        <label>Connection IDs<input name="connections" placeholder="Comma-separated connection IDs" /></label>
        <label>Only this email recipient (optional)<input name="recipient" type="email" /></label>
        <label>Policy expiration (optional)<input name="expires" type="datetime-local" /></label>
        {mode === "live" && <label>Action with unattended spending (optional)<input name="unattended" placeholder="One action name from the list above" /></label>}
        <label>Currency<select name="currency"><option value="USD">USD</option><option value="INR">INR</option></select></label>
        <label>Per-action amount ceiling<input name="limit" type="number" min="0" step="0.01" /></label>
        {mode === "live" && <label>Monthly spending ceiling<input name="monthly" type="number" min="0" step="0.01" /></label>}
        <p className="small-print">An unattended spending allowance requires both limits and the owner’s passkey.</p>
        <button className="button secondary wide" disabled={!can("policies:write")}>Propose policy</button>
      </form>
      <div className="form-divider">after trial and policy approval</div>
      <button className="button primary wide" disabled={!can("automations:activate")} onClick={() => activate("supervised")}>Activate supervised mode</button>
      <button className="button secondary wide" disabled={!can("automations:activate")} onClick={() => activate("live")}>Activate live mode</button>
    </div></Panel>
  </div>;
}

function Approvals({ can, organizationId, focusId }: { can: (p: string) => boolean; organizationId: string; focusId?: string }) {
  const [status, setStatus] = useState("pending");
  const { data, error, loading, load } = useResource<{ approvals: Approval[] }>(`/v1/approvals?status=${status}`);
  const [failure, setFailure] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(focusId || null);
  const [focused, setFocused] = useState<Approval | null>(null);
  useEffect(() => { if (focusId) setSelected(focusId); }, [focusId]);
  useEffect(() => {
    if (!focusId || data?.approvals.some(a => a.id === focusId)) { setFocused(null); return; }
    api<Approval>(`/v1/approvals/${encodeURIComponent(focusId)}`).then(setFocused).catch(() => setFocused(null));
  }, [focusId, data]);
  const decisionForm = (a: Approval) => <form className="approval-form" onSubmit={async e => { e.preventDefault(); const form = new FormData(e.currentTarget); const submitter = (e.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null; const decision = submitter?.value || "deny"; try { await api(`/v1/approvals/${a.id}/decide`, { method: "POST", body: { decision, reason: form.get("reason") || null, expected_version: a.version } }); await load(); } catch (err) { setFailure((err as Error).message); } }}><label className="grow">Decision note<input name="reason" placeholder="Optional reason for the audit history" maxLength={2000} /></label><div className="button-row"><button name="decision" value="deny" className="button secondary" disabled={!can("approvals:decide")}>Deny</button><button name="decision" value="approve" className="button primary" disabled={!can("approvals:decide")}><Icon name="check" size={16} />Approve exact action</button></div></form>;
  const rows = focused ? [focused, ...(data?.approvals || []).filter(a => a.id !== focused.id)] : (data?.approvals || []);
  return <><PageTitle eyebrow="HUMAN JUDGMENT, WHERE IT MATTERS" title="You have the final say." description="Review the proposed action, its cost and evidence before anything moves forward." /><div className="tabs">{["pending", "approved", "denied", "expired"].map(t => <button key={t} className={status === t ? "selected" : ""} onClick={() => setStatus(t)}>{human(t)}</button>)}</div><ErrorBox error={error || failure} retry={load} />{loading && !focused ? <Loading /> : rows.length ? rows.map(a => <Panel key={a.id} className="approval-card"><div className="panel-body"><div className="inline-between"><div className="approval-title"><span className="row-icon amber"><Icon name="shield" /></span><div><h2>{a.title}</h2><p>{a.external_system || "External action"} · {a.risk_tier}</p></div></div><Badge status={a.status}>{human(a.status)}</Badge></div><p>{a.summary}</p><div className="approval-meta"><span>Expires {date(a.expires_at)}</span><span>{a.required_approvals} approval{a.required_approvals > 1 ? "s" : ""} required</span><span>Estimated execution cost: {a.estimated_cost_usd ? money(a.estimated_cost_usd) : "not provided"}</span></div><button className="text-button" onClick={() => setSelected(selected === a.id ? null : a.id)}>{selected === a.id ? "Hide" : "Inspect"} proposed record and source evidence<Icon name="down" size={15} /></button>{selected === a.id && <div className="evidence-grid"><div><h3>Before</h3><JsonView value={a.records_before} /></div><div><h3>Proposed result</h3><JsonView value={a.records_after_preview} /></div><div className="span-two"><h3>Source evidence</h3><JsonView value={a.source_evidence} /></div></div>}{a.status === "pending" && (a.kind === "review" ? <OrderReview approval={a} organizationId={organizationId} canDecide={can("approvals:decide")} onDone={load} fallback={decisionForm(a)} /> : decisionForm(a))}</div></Panel>) : <Panel><Empty icon="shield" title={status === "pending" ? "Nothing waiting on you." : `No ${status} approvals`}>{status === "pending" ? "When a workflow needs your judgment, the proposed record and supporting evidence will appear here." : "Decisions remain in your audit history."}</Empty></Panel>}</>;
}

function Incidents({ can, organizationId, focusId }: { can: (p: string) => boolean; organizationId: string; focusId?: string }) {
  const [filter, setFilter] = useState(focusId ? "all" : "open");
  const { data, error, loading, load } = useResource<{ incidents: Row[] }>(filter === "all" ? "/v1/incidents?status=" : `/v1/incidents?status=${filter}`);
  const [failure, setFailure] = useState<string | null>(null);
  const rows = data?.incidents || [];
  return <><PageTitle eyebrow="OPERATIONAL RELIABILITY" title="Incidents and recovery" description="Review interrupted runs, dead-lettered background jobs and detected anomalies." /><UnsettledActions organizationId={organizationId} canControl={can("tasks:control")} /><div className="tabs">{["open", "resolved", "all"].map(t => <button key={t} className={filter === t ? "selected" : ""} onClick={() => setFilter(t)}>{human(t)}</button>)}</div><ErrorBox error={error || failure} retry={load} />{loading ? <Loading /> : rows.length ? rows.map(item => <Panel key={String(item.id)} className="approval-card"><div className="panel-body"><div className="inline-between"><div><h2>{String(item.summary)}</h2><p>{human(item.kind)} · {human(item.severity)}{focusId === String(item.id) ? " · Selected item" : ""}</p></div><Badge status={String(item.status)}>{human(item.status)}</Badge></div><div className="button-row">{Boolean(item.run_id) && <Link className="button secondary compact" href={`/runs/${String(item.run_id)}`}>Inspect run</Link>}{Boolean(item.automation_id) && <Link className="button secondary compact" href={`/automations/${String(item.automation_id)}`}>Open automation</Link>}{item.status === "open" && can("tasks:control") && <RetryJob incident={item} organizationId={organizationId} onDone={load} onError={setFailure} />}{item.status === "open" && can("tasks:control") && <button className="button primary compact" onClick={async () => { setFailure(null); try { await api(`/v1/incidents/${encodeURIComponent(String(item.id))}/resolve`, { method: "POST", body: { note: "Reviewed by operator in Gluons Web" } }); await load(); } catch (err) { setFailure((err as Error).message); } }}>Resolve incident</button>}</div><details><summary>Inspect diagnosis</summary><JsonView value={item.diagnosis} /></details></div></Panel>) : <Panel><Empty icon="shield" title={`No ${filter === "all" ? "" : filter + " "}incidents`}>Nothing in this list needs you.</Empty></Panel>}<AnomalyPanel /></>;
}

function TrialDetail({ id, can }: { id: string; can: (p: string) => boolean }) {
  const { data, error, loading, load } = useResource<Row>(`/v1/trials/${encodeURIComponent(id)}/results`);
  const [failure, setFailure] = useState<string | null>(null);
  if (loading) return <Loading />; if (!data) return <ErrorBox error={error} retry={load} />;
  const measured = data.measured as Row | undefined;
  return <>{Boolean(data.automation_id) && <Link className="back-link" href={`/automations/${String(data.automation_id)}`}>← Back to automation</Link>}<PageTitle eyebrow="TRIAL EVIDENCE" title={`Trial ${id}`} description={`${human(data.mode)} · ${human(data.status)}`} action={<Badge status={data.passed ? "verified" : "pending"}>{data.passed ? "Comparison passed" : "More evidence needed"}</Badge>} /><ErrorBox error={failure} /><Panel title="Summary"><div className="panel-body"><div className="stat-grid three"><Stat label="Measured runs" value={String(measured?.runs ?? "—")} icon="layers" note={`${measured?.completed || 0} completed`} /><Stat label="Labelled comparisons" value={String(measured?.labelled_cases ?? "—")} icon="check" note={`${measured?.correct_cases || 0} correct`} /><Stat label="External writes" value={String(measured?.external_writes ?? "—")} icon="shield" note="Must be zero in shadow and replay" /></div><p className="body-copy">{String(data.quality_basis || "")}</p>{Array.isArray(data.missing_evidence) && data.missing_evidence.map((item, i) => <div className="notice-box" key={i}>{String(item)}</div>)}{data.status === "running" && can("trials:write") && <button className="button primary" onClick={async () => { setFailure(null); try { await api(`/v1/trials/${encodeURIComponent(id)}/complete`, { method: "POST" }); await load(); } catch (e) { setFailure((e as Error).message); } }}>Complete trial</button>}<details><summary>View full recorded report</summary><JsonView value={data} /></details></div></Panel></>;
}

function PlanDetail({ id }: { id: string }) {
  const { data, error, loading, load } = useResource<Row>(`/v1/plans/${encodeURIComponent(id)}`);
  if (loading) return <Loading />; if (!data) return <ErrorBox error={error} retry={load} />;
  const required = Array.isArray(data.required_connections) ? data.required_connections as Row[] : [];
  return <><Link className="back-link" href="/explore">← Explore skills</Link><PageTitle eyebrow="AUTOMATION PLAN" title={human(data.skill_id)} description={String(data.goal || id)} action={<Badge status={String(data.status)}>{human(data.status)}</Badge>} /><Panel title="Plan summary"><div className="panel-body"><p className="body-copy">Default mode: {human(data.default_mode)}. Creating a plan never grants external action authority.</p>{required.map((item, i) => <div className="notice-box" key={i}>{human(item.capability)} · {human(item.status)}</div>)}<div className="button-row">{Boolean(data.skill_id) && <Link className="button primary" href={`/explore/${encodeURIComponent(String(data.skill_id))}`}>Open skill & create draft</Link>}</div><details><summary>Inspect plan specification</summary><JsonView value={data} /></details></div></Panel></>;
}

function Activity() {
  const { data, error, loading, load } = useResource<{ events: AuditEvent[] }>("/v1/audit/events?limit=200"); const [result, setResult] = useState("");
  return <><PageTitle title="A record you can follow." description="An append-only history of actions, decisions and permission changes." action={<button className="button secondary" onClick={async () => { try { const r = await api<Row>("/v1/audit/verify"); setResult(`Audit verification: ${json(r)}`); } catch (e) { setResult((e as Error).message); } }}><Icon name="shield" size={17} />Verify audit chain</button>} /><ErrorBox error={error} retry={load} />{result && <div className="notice-box" role="status">{result}</div>}<Panel>{loading ? <Loading /> : data?.events.length ? <div className="table-wrap"><table><thead><tr><th>Event</th><th>Actor</th><th>Category</th><th>Time</th><th>Sequence</th></tr></thead><tbody>{data.events.map(e => <tr key={e.seq}><td><strong>{human(e.event_type)}</strong><small className="table-subtitle">{e.resource_id}</small></td><td>{e.actor_kind}<small className="table-subtitle">{e.actor_id}</small></td><td><Badge>{e.category}</Badge></td><td>{date(e.created_at)}</td><td className="mono">#{e.seq}</td></tr>)}</tbody></table></div> : <Empty icon="clock" title="No recorded events yet">Activity will appear as you configure your business.</Empty>}</Panel></>;
}

function Connections({ path, can }: { path: string; can: (p: string) => boolean }) {
  const { data, error, loading, load } = useResource<{ connections: Row[] }>("/v1/connections"); const [failure, setFailure] = useState<string | null>(null); const [session, setSession] = useState<Row | null>(null); const [busy, setBusy] = useState(false); const [gmailSend, setGmailSend] = useState(false);
  useEffect(() => { if (path.startsWith("/setup/")) api<Row>(`/v1/connections/sessions/${path.split("/")[2]}`).then(setSession).catch(e => setFailure(e.message)); }, [path]);
  async function begin(provider: string) { setBusy(true); setFailure(null); try { setSession(await api<Row>("/v1/connections/sessions", { method: "POST", body: { provider, capabilities: provider === "gmail" ? ["read_order_messages", ...(gmailSend ? ["send_order_confirmations"] : [])] : [] } })); } catch (e) { setFailure((e as Error).message); } finally { setBusy(false); } }
  return <>{can("org:manage") && <Link className="back-link" href="/business-setup">← Return to business setup</Link>}<PageTitle title="Your tools. One workspace." description="Securely authorize provider accounts. Each automation still needs its own permission to act." /><ConnectionNotice /><ErrorBox error={failure} />{session && <Panel title="Connection setup"><div className="panel-body"><Badge status={String(session.status)}>{human(session.status)}</Badge><h3>{human(session.provider)}</h3><p>{String(session.next_step || session.message || "Review requested access, then continue to the provider’s secure authorization page.")}</p><p className="small-print">Expires {date(session.expires_at)}. A setup link alone never authorizes access.</p><JsonView value={session.requested_scopes || session.requirements || session.configuration_required || session.capabilities || []} />{["whatsapp_business", "shopify", "elevenlabs"].includes(String(session.provider)) && <ProviderConnect provider={String(session.provider)} can={can} />}<div className="button-row"><button className="button primary" disabled={!can("connections:manage") || session.status !== "requires_external_authorization"} onClick={async () => { try { const r = await api<Row>(`/v1/connections/sessions/${session.session_id || session.id}/authorize`, { method: "POST" }); const url = new URL(String(r.authorization_url)); if (url.protocol !== "https:") throw new Error("Provider authorization requires HTTPS."); window.location.assign(url.toString()); } catch (e) { setFailure((e as Error).message); } }}>Continue to provider<Icon name="arrow" size={16} /></button><button className="button secondary" onClick={async () => { try { setSession(await api<Row>(`/v1/connections/sessions/${session.session_id || session.id}`)); await load(); } catch (e) { setFailure((e as Error).message); } }}>Refresh status</button><button className="button danger-outline" onClick={async () => { try { setSession(await api<Row>(`/v1/connections/sessions/${session.session_id || session.id}/cancel`, { method: "POST" })); await load(); } catch (e) { setFailure((e as Error).message); } }}>Cancel setup</button><button className="text-button" onClick={() => setSession(null)}>Close</button></div></div></Panel>}
    <Panel title="Connected accounts"><ErrorBox error={error} retry={load} />{loading ? <Loading /> : data?.connections.length ? <div className="panel-body">{data.connections.map(c => <div className="connection-row" key={String(c.id)}><span className="row-icon"><Icon name="link" /></span><div className="grow"><strong>{String(c.account_display || c.provider)}</strong><small>{human(c.provider)} · {human(c.environment)} · ID {String(c.id)}</small><small>{Array.isArray(c.scopes) ? c.scopes.join(" · ") : "Scopes not reported"}</small></div><Badge status={String(c.status)}>{human(c.status)}</Badge><div className="button-row"><button className="button secondary compact" disabled={!can("connections:manage")} onClick={async () => { try { await api(`/v1/connections/${c.id}/verify`, { method: "POST" }); await load(); } catch (e) { setFailure((e as Error).message); } }}>Verify</button>{!c.account_confirmed && <button className="button primary compact" disabled={!can("connections:manage")} onClick={async () => { try { await api(`/v1/connections/${c.id}/confirm`, { method: "POST" }); await load(); } catch (e) { setFailure((e as Error).message); } }}>Confirm account</button>}<button className="button danger-outline compact" disabled={!can("connections:manage")} onClick={async () => { try { await api(`/v1/connections/${c.id}`, { method: "DELETE" }); await load(); } catch (e) { setFailure((e as Error).message); } }}>Disconnect</button></div></div>)}</div> : <Empty icon="link" title="A clean slate for your connections">Connect only the accounts your workflows need. Credentials stay encrypted on the server.</Empty>}</Panel><label className="checkbox-label"><input type="checkbox" checked={gmailSend} onChange={e => setGmailSend(e.target.checked)} /><span>Request Gmail confirmation sending as well as reading. Sending still requires a separate signed automation policy.</span></label><div className="provider-grid">{[{ id: "gmail", title: "Gmail", icon: "mail", text: "Read authorized orders and send approved messages through Google OAuth." }, { id: "whatsapp_business", title: "WhatsApp Business", icon: "link", text: "Sign in through Meta's own window and pick your business number. Personal WhatsApp is not supported." }, { id: "elevenlabs", title: "Telephone & ElevenLabs", icon: "pulse", text: "Requires an authorized inbound number or verified carrier forwarding and a real test call." }, { id: "shopify", title: "Shopify", icon: "box", text: "Install Gluons from Shopify, then choose this business. Identity and payment verification stay with the owner." }].map(p => <Panel key={p.id}><div className="panel-body"><span className="skill-icon tone-0"><Icon name={p.icon} size={24} /></span><h2>{p.title}</h2><p className="body-copy">{p.text}</p>{p.id === "gmail" ? <button className="button secondary" disabled={busy || !can("connections:manage")} onClick={() => begin(p.id)}>Review setup requirements<Icon name="arrow" size={16} /></button> : <ProviderConnect provider={p.id} can={can} />}</div></Panel>)}</div></>;
}

function Knowledge({ can }: { can: (p: string) => boolean }) {
  const { data, error, loading, load } = useResource<{ documents: Row[] }>("/v1/knowledge/documents"); const [failure, setFailure] = useState<string | null>(null);
  return <><PageTitle title="The context behind good work." description="Keep approved business knowledge in one tenant-scoped place. Documents provide context; they never change permissions." /><div className="detail-grid"><Panel title="Business knowledge"><ErrorBox error={error} retry={load} />{loading ? <Loading /> : data?.documents.length ? <div className="panel-body">{data.documents.map(d => <details className="knowledge-item" key={String(d.id)}><summary><Icon name="box" size={18} /><strong>{String(d.title)}</strong><Badge>{human(d.kind)}</Badge></summary><p>{String(d.body || d.excerpt || "")}</p><small>{date(d.created_at)}{d.source ? ` · ${d.source}` : ""}</small></details>)}</div> : <Empty icon="box" title="A shared source of context">Add your operating hours, product notes and approved business procedures.</Empty>}</Panel><Panel title="Add a note"><div className="panel-body"><ErrorBox error={failure} /><form onSubmit={async e => { e.preventDefault(); const form = e.currentTarget; const fields = Object.fromEntries(new FormData(form)); try { await api("/v1/knowledge/documents", { method: "POST", body: { ...fields, kind: "note", source: fields.source || null } }); form.reset(); await load(); } catch (err) { setFailure((err as Error).message); } }}><label>Title<input name="title" required maxLength={200} placeholder="Business hours and service area" /></label><label>Approved content<textarea name="body" rows={8} required placeholder="Add factual information your automations may use…" /></label><label>Source reference<input name="source" placeholder="Optional source URL or document reference" /></label><button className="button primary wide" disabled={!can("knowledge:write")}>Save knowledge<Icon name="plus" size={16} /></button></form></div></Panel></div></>;
}

function Costs({ org, can, onUpdate }: { org: Organization | null; can: (p: string) => boolean; onUpdate: () => Promise<void> }) {
  const { data, error, load } = useResource<Spending>("/v1/billing/usage"); const report = useResource<Row>("/v1/reports/roi"); const [failure, setFailure] = useState<string | null>(null); const [saved, setSaved] = useState(false);
  return <><PageTitle title="Clarity on every dollar." description="Recorded usage and explicit ceilings. Measured costs and estimated benefits remain separate." /><ErrorBox error={error || failure} retry={load} /><div className="stat-grid three"><Stat label="Recorded usage this month" value={data ? money(data.total_usd) : "—"} icon="money" note={data ? `From ${date(data.period_start)}` : "Loading recorded usage"} /><Stat label="Business monthly ceiling" value={org?.monthly_budget_usd ? money(org.monthly_budget_usd) : "Not set"} icon="shield" note="Checked server-side before spend" /><Stat label="Savings evidence" value="Evidence first" icon="chart" note="No savings assumed from completed tasks" /></div><div className="detail-grid"><Panel title="Usage ledger by provider">{data?.breakdown.length ? <div className="table-wrap"><table><thead><tr><th>Provider</th><th>Category</th><th>Basis</th><th>Events</th><th>Cost</th></tr></thead><tbody>{data.breakdown.map((r, i) => <tr key={i}><td>{r.provider}</td><td>{human(r.category)}</td><td><Badge>{r.cost_basis}</Badge></td><td>{r.events}</td><td>{money(r.cost_usd)}</td></tr>)}</tbody></table></div> : <Empty icon="money" title="No usage recorded yet">Usage is added when a task incurs a tracked cost. External vendor charges may need reconciliation.</Empty>}</Panel><Panel title="Keep spend in bounds"><div className="panel-body">{saved && <div className="success-box" role="status">Monthly budget saved.</div>}<form onSubmit={async e => { e.preventDefault(); setFailure(null); const f = new FormData(e.currentTarget); try { await api("/v1/organizations/current", { method: "PATCH", body: { monthly_budget_usd: f.get("budget") === "" ? null : Number(f.get("budget")) } }); await onUpdate(); await load(); setSaved(true); } catch (err) { setFailure((err as Error).message); } }}><label>Monthly business budget (USD)<input key={org?.monthly_budget_usd} name="budget" type="number" min="0" step="0.01" defaultValue={org?.monthly_budget_usd || ""} placeholder="Set a monthly ceiling" /></label><p className="body-copy">New chargeable work stops when recorded spend and reserved costs reach this ceiling.</p><button className="button primary" disabled={!can("billing:manage")}>Save monthly budget</button></form></div></Panel></div><Panel title="Proof & ROI"><div className="panel-body"><ErrorBox error={report.error} />{report.data ? <JsonView value={report.data} /> : <p className="body-copy">ROI needs baseline evidence, recorded time studies and verified costs. Your workspace will show those assumptions alongside any estimates.</p>}</div></Panel></>;
}

function Security({ session, org, can, onUpdate }: { session: Session; org: Organization | null; can: (p: string) => boolean; onUpdate: () => Promise<void> }) {
  const members = useResource<{ members: Row[] }>("/v1/organizations/current/members"); const sessions = useResource<{ sessions: Row[]; current: string }>("/v1/auth/sessions"); const assistants = useResource<{ assistants: Row[] }>("/v1/assistants"); const [error, setError] = useState<string | null>(null); const [notice, setNotice] = useState(""); const [mfa, setMfa] = useState<Row | null>(null);
  const isOwner = org?.role === "owner";
  const assignableRoles = isOwner ? ["owner", "admin", "operator", "approver", "viewer", "field_rep", "support"] : ["admin", "operator", "viewer", "field_rep", "support"];
  const recoveryCodes = Array.isArray(mfa?.recovery_codes) ? mfa.recovery_codes.map(String) : [];
  async function copyText(text: string, label: string) {
    try { await navigator.clipboard.writeText(text); setNotice(`${label} copied.`); }
    catch { setError(`Copy failed; select the ${label.toLowerCase()} manually.`); }
  }
  return <><PageTitle title="Trust starts with control." description={`Manage who can act for ${org?.name || "your business"}, review active sessions and stop external actions.`} /><ErrorBox error={error} />{notice && <div className="success-box" role="status">{notice}</div>}<Panel title="Your team"><ErrorBox error={members.error} retry={members.load} /><div className="panel-body">{members.data?.members.map(m => {
    const memberRole = String(m.role);
    const lockedByAuthority = !isOwner && ["owner", "approver"].includes(memberRole);
    const roleOptions = assignableRoles.includes(memberRole) ? assignableRoles : [memberRole, ...assignableRoles];
    return <div className="member-row" key={String(m.id)}><span className="user-avatar">{String(m.display_name || m.email || "?")[0]}</span><div className="grow"><strong>{String(m.display_name || m.email)}</strong><small>{String(m.email)}{m.approval_tier_limit ? ` · Approval tier up to ${String(m.approval_tier_limit)}` : ""}</small></div><Badge>{human(m.role)}</Badge>{can("members:manage") && <><select aria-label={`Role for ${m.email}`} className="member-role" disabled={lockedByAuthority} value={memberRole} onChange={async e => { try { await api(`/v1/organizations/current/members/${m.id}`, { method: "PATCH", body: { role: e.target.value } }); await members.load(); } catch (err) { setError((err as Error).message); } }}>{roleOptions.map(role => <option key={role}>{role}</option>)}</select><button className="button danger-outline compact" disabled={lockedByAuthority} onClick={async () => { try { await api(`/v1/organizations/current/members/${m.id}`, { method: "DELETE" }); await members.load(); } catch (err) { setError((err as Error).message); } }}>Remove member</button></>}</div>;
  })}{can("members:manage") && <form className="inline-form" onSubmit={async e => { e.preventDefault(); const form = e.currentTarget; const f = Object.fromEntries(new FormData(form)); try { await api("/v1/organizations/current/invitations", { method: "POST", body: f }); setNotice("Invitation sent through the configured account email delivery."); form.reset(); } catch (err) { setError((err as Error).message); } }}><label className="grow">Invite by email<input type="email" name="email" required placeholder="teammate@business.com" /></label><label>Role<select name="role">{[...(isOwner ? ["owner", "approver"] : []), "viewer", "operator", "admin", "field_rep", "support"].map(r => <option key={r}>{r}</option>)}</select></label><button className="button secondary">Send invitation<Icon name="arrow" size={16} /></button></form>}</div></Panel><div className="home-bottom"><Panel title="Connected assistants"><ErrorBox error={assistants.error} retry={assistants.load} /><div className="panel-body">{assistants.data?.assistants.length ? assistants.data.assistants.map(a => <div className="member-row" key={String(a.id)}><span className="row-icon"><Icon name="spark" /></span><div className="grow"><strong>{String(a.client_name || a.provider || a.client_id)}</strong><small>{human(a.status)} · {Array.isArray(a.scopes) ? a.scopes.join(", ") : ""}</small></div><button className="button danger-outline compact" disabled={!can("assistants:manage")} onClick={async () => { try { await api(`/v1/assistants/${a.id}/revoke`, { method: "POST" }); await assistants.load(); } catch (err) { setError((err as Error).message); } }}>Revoke</button></div>) : <Empty icon="spark" title="Your assistants connect here">Use a compatible remote MCP client to authorize Gluons. Each authorization can be revoked independently.</Empty>}</div></Panel><Panel title="Account security"><div className="panel-body"><p className="body-copy">Signed in as <strong>{session.user.email}</strong>. Add an authenticator for a second layer of protection.</p><PasskeySettings /><button className="button secondary" onClick={async () => { try { setMfa(await api<Row>("/v1/auth/mfa/enroll", { method: "POST" })); } catch (err) { setError((err as Error).message); } }}>Set up authenticator</button>{mfa && <div className="mfa-setup"><p>Store this authenticator setup in your password manager. Keep it private.</p>{Boolean(mfa.secret) && <div className="notice-box"><div><strong>Setup key:</strong> <code className="mono">{String(mfa.secret)}</code></div><button type="button" className="button secondary compact" onClick={() => void copyText(String(mfa.secret), "Authenticator setup key")}>Copy key</button></div>}{Boolean(mfa.otpauth_uri) && <details><summary>Manual authenticator URI</summary><code className="mono">{String(mfa.otpauth_uri)}</code></details>}{recoveryCodes.length > 0 && <div className="notice-box"><div><strong>Recovery codes (shown once):</strong><ul className="plain-list">{recoveryCodes.map(code => <li key={code}><code className="mono">{code}</code></li>)}</ul></div><button type="button" className="button secondary compact" onClick={() => void copyText(recoveryCodes.join("\n"), "Recovery codes")}>Copy recovery codes</button></div>}<form onSubmit={async e => { e.preventDefault(); try { const result = await api<Row>("/v1/auth/mfa/confirm", { method: "POST", body: Object.fromEntries(new FormData(e.currentTarget)) }); setMfa(result); setNotice("Authenticator enabled. Save the recovery codes securely."); await onUpdate(); } catch (err) { setError((err as Error).message); } }}><label>Authenticator code<input name="code" required autoComplete="one-time-code" /></label><button className="button primary">Confirm authenticator</button></form></div>}</div></Panel></div><Panel title="Sign-in sessions"><ErrorBox error={sessions.error} retry={sessions.load} /><div className="panel-body">{sessions.data?.sessions.map(s => <div className="member-row" key={String(s.id)}><span className="row-icon"><Icon name="shield" /></span><div className="grow"><strong>{s.id === sessions.data?.current ? "This session" : "Signed-in session"}</strong><small>{String(s.user_agent || "Unknown browser")} · {date(s.created_at)}</small></div><button className="button secondary compact" onClick={async () => { try { await api(`/v1/auth/sessions/${s.id}`, { method: "DELETE" }); if (s.id === sessions.data?.current) await onUpdate(); else await sessions.load(); } catch (err) { setError((err as Error).message); } }}>Revoke session</button></div>)}</div></Panel>{can("emergency:stop") && <Panel title="Emergency control"><div className="panel-body inline-between"><div><h3>Stop new external actions</h3><p className="body-copy">Immediately fence new side effects for this business. Already committed actions remain in the audit history.</p></div><button className="button danger-outline" onClick={async () => { try { await api("/v1/organizations/current/emergency-stop", { method: "POST", body: { active: !org?.emergency_stop_at } }); await onUpdate(); } catch (err) { setError((err as Error).message); } }}><Icon name="stop" size={17} />{org?.emergency_stop_at ? "Release emergency stop" : "Stop external actions"}</button></div></Panel>}</>;
}

function AssistantConsent() {
  const [consent, setConsent] = useState<Row | null>(null); const [error, setError] = useState<string | null>(null); const [requestId, setRequestId] = useState(""); const [busy, setBusy] = useState(false);
  useEffect(() => { const id = new URLSearchParams(window.location.search).get("request_id") || ""; setRequestId(id); if (id) api<Row>(`/v1/assistants/consent/${encodeURIComponent(id)}`).then(setConsent).catch(e => setError(e.message)); else setError("This authorization request is missing its request ID."); }, []);
  async function decide(approve: boolean) { setBusy(true); try { const r = await api<{ redirect_url: string }>(`/v1/assistants/consent/${encodeURIComponent(requestId)}`, { method: "POST", body: { approve } }); const target = new URL(r.redirect_url); if (!["https:", "http:"].includes(target.protocol)) throw new Error("Unsupported assistant callback URL."); window.location.assign(target.toString()); } catch (e) { setError((e as Error).message); setBusy(false); } }
  return <><PageTitle eyebrow="ASSISTANT AUTHORIZATION" title="Connect an assistant, on your terms." description="This authorizes access to Gluons. It does not connect provider accounts or sign automation policies." /><ErrorBox error={error} />{consent && <Panel title={String(consent.client_name || "Assistant access request")}><div className="panel-body narrow"><dl className="facts"><div><dt>Business</dt><dd>{String(consent.organization_name)}</dd></div><div><dt>Client</dt><dd>{String(consent.client_id)} (name not verified)</dd></div><div><dt>Requested scopes</dt><dd>{Array.isArray(consent.scopes) ? consent.scopes.join(", ") : String(consent.scopes)}</dd></div><div><dt>Expires</dt><dd>{date(consent.expires_at)}</dd></div><div><dt>Callback</dt><dd className="mono">{String(consent.redirect_uri)}</dd></div></dl><div className="notice-box"><Icon name="shield" size={18} />{String(consent.notice || "The assistant receives only the granted permissions for the selected business. Financial and legal authority remains on Gluons Web.")}</div><div className="button-row"><button className="button secondary" disabled={busy} onClick={() => decide(false)}>Deny access</button><button className="button primary" disabled={busy} onClick={() => decide(true)}>Authorize assistant<Icon name="arrow" size={17} /></button></div></div></Panel>}</>;
}
function AcceptInvite({ onDone }: { onDone: () => Promise<void> }) {
  const [error, setError] = useState<string | null>(null); const [notice, setNotice] = useState("");
  return <Panel title="Join a business"><div className="panel-body"><p>Accept the invitation sent to your verified email address.</p><ErrorBox error={error} />{notice && <div className="success-box">{notice}</div>}<button className="button primary" onClick={async () => { const p = new URLSearchParams(window.location.search); try { await api(`/v1/organizations/${encodeURIComponent(p.get("org") || "")}/invitations/accept`, { method: "POST", body: { token: p.get("token") } }); setNotice("Invitation accepted. Choose this business from your workspace selector."); await onDone(); } catch (e) { setError((e as Error).message); } }}>Accept invitation</button></div></Panel>;
}

function TrialStudio({ automation, can, onChange }: { automation: Automation; can: (p: string) => boolean; onChange: () => Promise<void> }) {
  const trials = useResource<{ trials: Row[] }>("/v1/trials");
  const [report, setReport] = useState<Row | null>(null); const [error, setError] = useState<string | null>(null);
  const rows = trials.data?.trials.filter(t => t.automation_id === automation.id) || [];
  const measured = report?.measured as Row | undefined;
  return <><div className="detail-grid"><Panel title="Trial Studio"><div className="panel-body"><p className="body-copy">Test against explicit expected outcomes. A completed trial is not a passing trial unless the comparison set meets the server’s quality requirements.</p><ErrorBox error={error || trials.error} />{rows.length ? rows.map(t => <div className="member-row" key={String(t.id)}><span className="row-icon"><Icon name="spark" /></span><div className="grow"><strong>{human(t.mode)}</strong><small>{date(t.created_at)} · {human(t.status)}</small></div><button className="button secondary compact" onClick={async () => { try { setReport(await api<Row>(`/v1/trials/${t.id}/results`)); } catch (e) { setError((e as Error).message); } }}>Inspect report</button>{t.status !== "completed" && can("trials:write") && <button className="button secondary compact" onClick={async () => { try { setReport(await api<Row>(`/v1/trials/${t.id}/complete`, { method: "POST" })); await trials.load(); await onChange(); } catch (e) { setError((e as Error).message); } }}>Complete trial</button>}</div>) : <Empty icon="spark" title="Start with evidence">Replay and shadow trials produce no external writes.</Empty>}</div></Panel><Panel title="Define a comparison"><div className="panel-body"><form onSubmit={async e => {
    e.preventDefault(); setError(null); const f = new FormData(e.currentTarget);
    const baselineMethod = String(f.get("baseline") || "").trim();
    const baselineCasesRaw = String(f.get("baseline_cases") || "").trim();
    const minCases = Number(f.get("minimum"));
    const minAccuracyPct = Number(f.get("min_accuracy"));
    try {
      await api(`/v1/automations/${automation.id}/start-trial`, {
        method: "POST",
        body: {
          expected_version: automation.version,
          mode: f.get("mode"),
          comparator: { expected_outcomes: JSON.parse(String(f.get("outcomes"))), pass_criteria: { min_cases: minCases, min_accuracy: minAccuracyPct / 100 } },
          baseline: baselineMethod && baselineCasesRaw ? { method: baselineMethod, cases: Number(baselineCasesRaw) } : null,
          budget_usd: f.get("budget") ? Number(f.get("budget")) : null,
        },
      });
      await trials.load(); await onChange();
    } catch (err) { setError(err instanceof SyntaxError ? "Expected outcomes must be a valid JSON object indexed by source event ID." : (err as Error).message); }
  }}><label>Trial mode<select name="mode"><option value="shadow">Shadow · process inputs without external writes</option><option value="historical_replay">Historical replay · evaluate past inputs</option></select></label><label>Minimum labelled cases<input name="minimum" type="number" min="1" max="10000" defaultValue="10" required /></label><label>Minimum accuracy (%)<input name="min_accuracy" type="number" min="1" max="100" defaultValue="95" required /></label><label>Expected outcomes by source event ID<textarea name="outcomes" rows={6} defaultValue="{}" spellCheck={false} required /></label><label>Baseline method<input name="baseline" placeholder="How did you measure the existing workflow?" /></label><label>Baseline cases (optional)<input name="baseline_cases" type="number" min="1" placeholder="Measured baseline sample count" /></label><label>Trial budget (USD)<input name="budget" type="number" min="0" step="0.01" /></label><button className="button primary wide" disabled={!can("trials:write")}>Start defined trial<Icon name="play" size={16} /></button></form></div></Panel></div>{report && <Panel title="Trial evidence"><div className="panel-body"><div className="inline-between"><Badge status={report.passed ? "verified" : "pending"}>{report.passed ? "Comparison passed" : "More evidence needed"}</Badge><span className="subtle">{human(report.mode)} · {human(report.status)}</span></div><div className="stat-grid three" style={{ marginTop: 20 }}><Stat label="Measured runs" value={String(measured?.runs ?? "—")} icon="layers" note={`${measured?.completed || 0} completed`} /><Stat label="Labelled comparisons" value={String(measured?.labelled_cases ?? "—")} icon="check" note={`${measured?.correct_cases || 0} correct`} /><Stat label="External writes" value={String(measured?.external_writes ?? "—")} icon="shield" note="Must be zero in shadow and replay" /></div><p className="body-copy">{String(report.quality_basis)}</p>{Array.isArray(report.missing_evidence) && report.missing_evidence.map((item, i) => <div className="notice-box" key={i}>{String(item)}</div>)}<details><summary>View full recorded report</summary><JsonView value={report} /></details></div></Panel>}<TrialEvidence automationId={automation.id} version={automation.version} status={String(automation.status)} mode={String(automation.mode)} trials={rows} can={can} onChange={async () => { await trials.load(); await onChange(); }} /></>;
}

function RunDetail({ id }: { id: string }) {
  const { data, error, loading, load } = useResource<Row>(`/v1/runs/${id}`); const [diagnosis, setDiagnosis] = useState<Row | null>(null); const [failure, setFailure] = useState<string | null>(null);
  if (loading) return <Loading />; if (!data) return <ErrorBox error={error} retry={load} />;
  const events = Array.isArray(data.events) ? data.events as Row[] : []; const receipts = Array.isArray(data.receipts) ? data.receipts as Row[] : [];
  return <><Link className="back-link" href={`/automations/${data.automation_id}`}>← Back to automation</Link><PageTitle title="Every step, accounted for." description={`${id} · ${human(data.source)} · ${human(data.mode)}`} action={<Badge status={String(data.status)}>{human(data.status)}</Badge>} /><ErrorBox error={failure} />{data.status === "reconciliation_required" && <div className="notice-box"><Icon name="alert" /><span>A write in this task never got a clear answer. <Link href="/incidents"><strong>Check it now</strong></Link></span></div>}<div className="detail-grid"><Panel title="Execution timeline"><div className="panel-body">{events.length ? events.map(e => <div className="activity-item" key={String(e.seq)}><span className="activity-symbol"><Icon name="clock" size={16} /></span><div><strong>{human(e.type)}</strong><small>{date(e.at)}</small><details><summary>Inspect event</summary><JsonView value={e.data} /></details></div></div>) : <Empty icon="clock" title="No events recorded">Refresh after the worker processes this run.</Empty>}</div></Panel><Panel title="Outcome and diagnosis"><div className="panel-body"><dl className="facts"><div><dt>Recorded cost</dt><dd>{money(data.cost_usd)}</dd></div><div><dt>Started</dt><dd>{date(data.started_at)}</dd></div><div><dt>Finished</dt><dd>{date(data.finished_at)}</dd></div></dl><JsonView value={data.outcome} /><button className="button secondary" onClick={async () => { try { setDiagnosis(await api<Row>(`/v1/runs/${id}/diagnosis`)); } catch (e) { setFailure((e as Error).message); } }}>Inspect failure diagnosis</button>{diagnosis && <JsonView value={diagnosis} />}</div></Panel></div><Panel title="Verified receipts"><div className="panel-body">{receipts.length ? receipts.map(r => <div className="receipt" key={String(r.id)}><div className="inline-between"><strong>{human(r.action)}</strong><Badge status={r.verified ? "verified" : "pending"}>{r.verified ? "Verified by readback" : human(r.status)}</Badge></div><p>{human(r.environment)} · {String(r.provider)}</p><JsonView value={r} /></div>) : <Empty icon="shield" title="No external receipts">Shadow results are previews; a model response is never external transaction proof.</Empty>}</div></Panel></>;
}







