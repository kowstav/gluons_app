"use client";

import { FormEvent, ReactNode, useState } from "react";
import { api, Organization, Row, Session } from "@/lib/api";
import { Alert, Heading, human, Section, Tag, useOwnerResource, Waiting } from "./business-ui";
import { YourAccount } from "./data-rights";
import { GoogleResult, GoogleSettings } from "./google-sign-in";
import Icon from "./icon";
import PasskeySettings from "./passkey-settings";
import { AuthenticatorSettings, Outcome, useChange } from "./second-factor";

type Member = { id: string; user_id: string; email: string; display_name: string; role: string; approval_tier_limit: string | null };
type Invitation = { id: string; email: string; role: string; expires_at: string };

const OWNER_ROLES = ["owner", "admin", "operator", "approver", "viewer", "field_rep", "support"];
const ADMIN_ROLES = OWNER_ROLES.filter(role => !["owner", "approver"].includes(role));
const DECIDES = ["owner", "approver"];
const ROLE_HELP: Record<string, string> = {
  owner: "Full control, including spending and deletion",
  admin: "Manages the team, connections and automations. Cannot approve.",
  approver: "Approves actions, up to the limit you set",
  operator: "Runs automations day to day",
  viewer: "Can look, cannot change anything",
  field_rep: "Helps with setup while an owner consents",
  support: "Sees task status only",
};
const LIMITS = [
  ["", "No limit"], ["R3", "Up to purchases and refunds"], ["R2", "Up to messages and bookings"],
  ["R1", "Drafts only"], ["R0", "Reports only"],
] as const;
const limitLabel = (tier: string | null) => tier === "R4" ? "No limit" : LIMITS.find(([value]) => value === (tier || ""))?.[1] || String(tier);
const roleName = (role: string) => human(role).replace(/^\w/, letter => letter.toUpperCase());
const when = (value: string) => new Date(value).toLocaleDateString(undefined, { month: "short", day: "numeric" });

function Person({ name, children }: { name: string; children: ReactNode }) {
  return <div className="t-person"><span className="t-avatar" aria-hidden="true">{(name[0] || "?").toUpperCase()}</span><div>{children}</div></div>;
}

function Team({ organizationId, isOwner, canManage, selfId }: {
  organizationId: string; isOwner: boolean; canManage: boolean; selfId: string;
}) {
  const members = useOwnerResource<{ members: Member[] }>("/v1/organizations/current/members", organizationId);
  const invitations = useOwnerResource<{ invitations: Invitation[] }>(canManage ? "/v1/organizations/current/invitations" : null, organizationId);
  const change = useChange();
  const [removing, setRemoving] = useState("");
  const assignable = isOwner ? OWNER_ROLES : ADMIN_ROLES;
  const send = (path: string, method: string, body?: unknown) =>
    api(`/v1/organizations/current/${path}`, { method, body, expectedOrganization: organizationId });

  async function update(member: Member, body: Record<string, unknown>, done: string) {
    await change.run(async () => { await send(`members/${member.id}`, "PATCH", body); }, done);
    // A refused change puts the saved value back.
    await members.load();
  }
  async function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = Object.fromEntries(new FormData(form));
    if (await change.run(() => send("invitations", "POST", fields), `Invitation sent to ${fields.email}. It works for 7 days.`)) form.reset();
    await invitations.load();
  }

  // The server refuses to leave a business without an owner, so the last one gets no Remove button.
  const lastOwner = (members.data?.members || []).filter(member => member.role === "owner").length <= 1;

  return <Section title="Your team">
    <Outcome change={change} />
    <Alert error={members.error} retry={members.load} />
    {!members.data && !members.error && <Waiting label="Loading your team…" />}
    <ul className="t-list" aria-label="Team members">{members.data?.members.map(member => {
      const name = member.display_name || member.email;
      const locked = !isOwner && DECIDES.includes(member.role);
      const roles = assignable.includes(member.role) ? assignable : [member.role, ...assignable];
      return <li key={member.id}>
        <Person name={name}>
          <strong>{name}{member.user_id === selfId ? " (you)" : ""}</strong>
          <span>{member.email}</span>
          <span>{ROLE_HELP[member.role] || human(member.role)}</span>
        </Person>
        <div className="t-controls">
          {canManage ? <label>Role
            <select aria-label={`Role for ${member.email}`} disabled={locked || change.busy} value={member.role}
              onChange={event => void update(member, { role: event.target.value }, `${name} is now ${human(event.target.value)}.`)}>
              {roles.map(role => <option key={role} value={role}>{roleName(role)}</option>)}
            </select></label> : <Tag>{roleName(member.role)}</Tag>}
          {DECIDES.includes(member.role) && (isOwner ? <label>Can approve
            <select aria-label={`Approval limit for ${member.email}`} disabled={change.busy}
              value={member.approval_tier_limit === "R4" ? "" : member.approval_tier_limit || ""}
              onChange={event => void update(member, { approval_tier_limit: event.target.value || null },
                `${name}: ${limitLabel(event.target.value || null).toLowerCase()}. It applies from now on.`)}>
              {LIMITS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label> : <span className="t-limit">Approves: {limitLabel(member.approval_tier_limit).toLowerCase()}</span>)}
          {canManage && !(member.role === "owner" && lastOwner) && (removing === member.id
            ? <span className="t-confirm"><button type="button" className="button danger-outline" disabled={change.busy}
                onClick={async () => { await change.run(() => send(`members/${member.id}`, "DELETE"), `${name} no longer has access.`); setRemoving(""); await Promise.all([members.load(), invitations.load()]); }}>
                Remove {name}</button><button type="button" className="button secondary" onClick={() => setRemoving("")}>Keep</button></span>
            : <button type="button" className="button secondary" aria-label={`Remove ${member.email}`} disabled={locked || change.busy}
                onClick={() => setRemoving(member.id)}>Remove</button>)}
        </div>
      </li>;
    })}</ul>
    {canManage && <>
      <form className="t-form" onSubmit={invite}>
        <label className="grow">Invite by email<input type="email" name="email" required maxLength={320} placeholder="teammate@business.com" /></label>
        <label>Role<select name="role" defaultValue="viewer">{assignable.map(role => <option key={role} value={role}>{roleName(role)}</option>)}</select></label>
        <button className="button primary" disabled={change.busy}>Send invitation</button>
      </form>
      <h3 className="t-subhead">Pending invitations</h3>
      <Alert error={invitations.error} retry={invitations.load} />
      {invitations.data?.invitations.length === 0 && <p className="t-muted">Nobody is waiting to join.</p>}
      <ul className="t-list" aria-label="Pending invitations">{invitations.data?.invitations.map(item => {
        const locked = !isOwner && DECIDES.includes(item.role);
        return <li key={item.id}>
          <Person name={item.email}><strong>{item.email}</strong><span>Invited as {human(item.role)} · works until {when(item.expires_at)}</span></Person>
          <div className="t-controls"><button type="button" className="button secondary" aria-label={`Cancel invitation for ${item.email}`}
            title={locked ? "Only an owner can cancel this one" : undefined} disabled={locked || change.busy}
            onClick={async () => { await change.run(() => send(`invitations/${item.id}`, "DELETE"), `The invitation for ${item.email} no longer works.`); await invitations.load(); }}>
            Cancel</button></div>
        </li>;
      })}</ul>
    </>}
  </Section>;
}

function Assistants({ organizationId, canManage }: { organizationId: string; canManage: boolean }) {
  const assistants = useOwnerResource<{ assistants: Row[] }>("/v1/assistants", organizationId);
  const change = useChange();
  return <Section title="Connected assistants">
    <Outcome change={change} />
    <Alert error={assistants.error} retry={assistants.load} />
    {assistants.data?.assistants.length === 0 && <p className="t-muted">No assistant is connected yet. Add Gluons in ChatGPT, Claude or another assistant, and it appears here.</p>}
    <ul className="t-list" aria-label="Connected assistants">{assistants.data?.assistants.map(item => {
      const name = String(item.client_name || item.provider || item.client_id);
      return <li key={String(item.id)}>
        <Person name={name}><strong>{name}</strong><span>{human(item.status)}{Array.isArray(item.scopes) ? ` · ${item.scopes.map(scope => human(String(scope).replace("gluons.", ""))).join(", ")}` : ""}</span></Person>
        <div className="t-controls"><button type="button" className="button secondary" disabled={!canManage || change.busy}
          onClick={async () => { await change.run(() => api(`/v1/assistants/${item.id}/revoke`, { method: "POST" }), `${name} is disconnected.`); await assistants.load(); }}>Revoke</button></div>
      </li>;
    })}</ul>
  </Section>;
}

function AccountSecurity({ session, google, onUpdate }: { session: Session; google: GoogleResult; onUpdate: () => Promise<void> }) {
  return <Section title="Account security">
    <p className="t-muted">Signed in as <strong>{session.user.email}</strong>.</p>
    <div className="t-block"><div className="t-row"><div><strong>Passkey</strong><span>Sign in with your fingerprint, face or device PIN, and approve spending.</span></div></div><PasskeySettings /></div>
    <GoogleSettings result={google} />
    <AuthenticatorSettings onUpdate={onUpdate} />
  </Section>;
}

/** "Chrome on Windows" reads better than the raw browser string. */
function device(agent: unknown) {
  const text = String(agent || "");
  const browser = /Edg\//.test(text) ? "Edge" : /OPR\//.test(text) ? "Opera" : /Firefox\/|FxiOS/.test(text) ? "Firefox"
    : /Chrome\/|CriOS/.test(text) ? "Chrome" : /Safari\//.test(text) ? "Safari" : "";
  const system = /iPhone/.test(text) ? "iPhone" : /iPad/.test(text) ? "iPad" : /Android/.test(text) ? "Android"
    : /Mac OS X/.test(text) ? "Mac" : /Windows/.test(text) ? "Windows" : /Linux/.test(text) ? "Linux" : "";
  return browser && system ? `${browser} on ${system}` : browser || system || "Unknown browser";
}

function Sessions({ onUpdate }: { onUpdate: () => Promise<void> }) {
  const sessions = useOwnerResource<{ sessions: Row[]; current: string }>("/v1/auth/sessions", "");
  const change = useChange();
  return <Section title="Sign-in sessions">
    <Outcome change={change} />
    <Alert error={sessions.error} retry={sessions.load} />
    <ul className="t-list" aria-label="Sign-in sessions">{sessions.data?.sessions.map(item => {
      const current = item.id === sessions.data?.current;
      return <li key={String(item.id)}>
        <Person name={device(item.user_agent)}><strong>{device(item.user_agent)}{current ? " (this session)" : ""}</strong>
          {Boolean(item.ip) && <span>{String(item.ip)}</span>}<span>Since {new Date(String(item.created_at)).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</span></Person>
        <div className="t-controls"><button type="button" className="button secondary" disabled={change.busy}
          onClick={async () => { await change.run(() => api(`/v1/auth/sessions/${item.id}`, { method: "DELETE" }), "That session is signed out."); if (current) await onUpdate(); else await sessions.load(); }}>
          {current ? "Sign out here" : "Revoke session"}</button></div>
      </li>;
    })}</ul>
  </Section>;
}

export function Security({ session, google, org, can, onUpdate }: {
  session: Session; google: GoogleResult; org: Organization | null; can: (permission: string) => boolean; onUpdate: () => Promise<void>;
}) {
  const organizationId = session.active_organization_id || "";
  const stop = useChange();
  return <div className="t-page">
    <Heading eyebrow="YOUR WORKSPACE" title="Trust starts with control."
      description={`Manage who can act for ${org?.name || "your business"}, review active sessions and stop external actions.`} />
    <Team organizationId={organizationId} isOwner={org?.role === "owner"} canManage={can("members:manage")} selfId={session.user.id} />
    <Assistants organizationId={organizationId} canManage={can("assistants:manage")} />
    <AccountSecurity session={session} google={google} onUpdate={onUpdate} />
    <Sessions onUpdate={onUpdate} />
    <YourAccount email={session.user.email} />
    {can("emergency:stop") && <Section title="Emergency control"><Outcome change={stop} />
      <div className="t-stop"><div><strong>Stop new external actions</strong><p className="t-muted">Blocks every new action for this business straight away. Finished actions stay in the history.</p></div>
        <button type="button" className="button danger-outline" disabled={stop.busy}
          onClick={() => void stop.run(async () => { await api("/v1/organizations/current/emergency-stop", { method: "POST", body: { active: !org?.emergency_stop_at }, expectedOrganization: organizationId }); await onUpdate(); })}>
          <Icon name="stop" size={17} />{org?.emergency_stop_at ? "Release emergency stop" : "Stop external actions"}</button></div></Section>}
  </div>;
}

/** Opened from the invitation email. It works before the person has any business of their own. */
export function AcceptInvite({ email, onDone, onSignOut }: { email: string; onDone: () => Promise<void>; onSignOut: () => Promise<void> }) {
  const change = useChange();
  async function accept() {
    const params = new URLSearchParams(window.location.search);
    const organization = encodeURIComponent(params.get("org") || "");
    await change.run(async () => {
      await api(`/v1/organizations/${organization}/invitations/accept`, { method: "POST", body: { token: params.get("token") || "" } });
      await api(`/v1/organizations/${organization}/select`, { method: "POST" });
      await onDone();
    });
  }
  return <main className="onboarding-page"><div className="onboarding-card t-page">
    <h1>Join a business</h1>
    <p>The invitation has to be for <strong>{email}</strong>, the address you are signed in with.</p>
    <Outcome change={change} />
    <button type="button" className="button primary wide" disabled={change.busy} onClick={() => void accept()}>{change.busy ? "Joining…" : "Accept invitation"}</button>
    <button type="button" className="button secondary wide" onClick={() => void onSignOut()}>Use another address</button>
  </div></main>;
}
