"use client";

import Link from "next/link";
import { FormEvent, ReactNode, useCallback, useEffect, useState } from "react";
import { api, Session } from "@/lib/api";
import { signInWithPasskey } from "@/lib/passkeys";
import { qrCode } from "@/lib/qr";
import { Alert } from "./business-ui";
import Icon, { Brand } from "./icon";
import PasskeySettings from "./passkey-settings";

type FactorStatus = {
  enabled: boolean; enabled_at: string | null; recovery_codes_left: number | null; passkey_can_reset: boolean;
  has_passkey: boolean; mailbox_proved: boolean; recovery: { ready_at: string; expires_at: string; ready: boolean } | null;
};
type Setup = { secret: string; otpauth_uri: string; ticket?: string };

const dateTime = (value: string) => new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

/** Runs one change at a time and reports it in words, next to where it was made. */
export function useChange() {
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  async function run(work: () => Promise<unknown>, done = "") {
    setBusy(true); setError(null); setNotice("");
    try { await work(); setNotice(done); return true; }
    catch (err) { setError((err as Error).message); return false; }
    finally { setBusy(false); }
  }
  return { error, notice, busy, run, setNotice, setError };
}

export function Outcome({ change }: { change: ReturnType<typeof useChange> }) {
  return <><Alert error={change.error} />{change.notice && <p className="t-done" role="status"><Icon name="check" size={16} />{change.notice}</p>}</>;
}

function useFactor() {
  const [status, setStatus] = useState<FactorStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    try { setStatus(await api<FactorStatus>("/v1/auth/mfa")); setError(null); }
    catch (err) { setError((err as Error).message); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  return { status, error, load };
}

function QrImage({ text }: { text: string }) {
  const grid = qrCode(text);
  if (!grid) return null;
  const size = grid.length + 8;
  const cells = grid.map((row, y) => row.map((dark, x) => dark ? `M${x + 4} ${y + 4}h1v1h-1z` : "").join("")).join("");
  return <svg className="t-qr" viewBox={`0 0 ${size} ${size}`} role="img" aria-label="QR code for your authenticator app" shapeRendering="crispEdges">
    <rect width={size} height={size} fill="#fff" /><path d={cells} fill="#0E1512" /></svg>;
}

function CodeForm({ label, action, busy, children, onSubmit }: {
  label: string; action: string; busy: boolean; children?: ReactNode; onSubmit: (code: string) => Promise<unknown>;
}) {
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    await onSubmit(String(new FormData(form).get("code") || "").trim());
    form.reset();
  }
  return <form className="t-form" onSubmit={event => void submit(event)}>
    <label className="grow">{label}<input name="code" required minLength={6} maxLength={32} autoComplete="one-time-code" autoCapitalize="characters" /></label>
    <button className="button primary" disabled={busy}>{action}</button>{children}
  </form>;
}

/** Scan or type the key, then prove it works before anything changes. */
function SetupSteps({ setup, busy, copy, onCode, onCancel }: {
  setup: Setup; busy: boolean; copy: (text: string, label: string) => Promise<void>; onCode: (code: string) => Promise<unknown>; onCancel: () => void;
}) {
  return <div className="t-setup">
    <ol className="t-steps">
      <li>Scan this with your authenticator app, or <a href={setup.otpauth_uri}>open it on this phone</a>.<QrImage text={setup.otpauth_uri} />
        <div className="t-key"><strong>Setup key:</strong> <code className="mono">{setup.secret}</code>
          <button type="button" className="button secondary" onClick={() => void copy(setup.secret, "Authenticator setup key")}>Copy key</button></div>
        <details><summary>Manual authenticator URI</summary><code className="mono">{setup.otpauth_uri}</code></details></li>
      <li>Enter the 6-digit code the app shows. Nothing changes until it works.
        <CodeForm label="Authenticator code" action="Confirm authenticator" busy={busy} onSubmit={onCode}>
          <button type="button" className="button secondary" onClick={onCancel}>Not now</button></CodeForm></li>
    </ol>
  </div>;
}

function RecoveryCodes({ codes, copy, onDone }: { codes: string[]; copy: (text: string, label: string) => Promise<void>; onDone: () => void }) {
  return <div className="t-setup"><p><strong>Recovery codes (shown once):</strong> each one signs you in once if your phone is lost. Keep them outside the phone.</p>
    <ul className="t-codes">{codes.map(code => <li key={code}><code className="mono">{code}</code></li>)}</ul>
    <div className="button-row"><button type="button" className="button secondary" onClick={() => void copy(codes.join("\n"), "Recovery codes")}>Copy recovery codes</button>
      <button type="button" className="button primary" onClick={onDone}>I saved them</button></div></div>;
}

/** The authenticator part of Account security: turn it on, change it, renew codes, turn it off. */
export function AuthenticatorSettings({ onUpdate }: { onUpdate: () => Promise<void> }) {
  const factor = useFactor();
  const change = useChange();
  const [setup, setSetup] = useState<Setup | null>(null);
  const [codes, setCodes] = useState<string[]>([]);
  const [asking, setAsking] = useState<"" | "replace" | "recovery-codes" | "turn-off">("");
  const status = factor.status;

  async function copy(text: string, label: string) {
    try { await navigator.clipboard.writeText(text); change.setNotice(`${label} copied.`); }
    catch { change.setError(`Copy failed; select the ${label.toLowerCase()} manually.`); }
  }
  async function confirm(code: string) {
    await change.run(async () => {
      const result = setup?.ticket
        ? await api<{ recovery_codes: string[] }>("/v1/auth/mfa/replace/confirm", { method: "POST", body: { ticket: setup.ticket, code } })
        : await api<{ recovery_codes: string[] }>("/v1/auth/mfa/confirm", { method: "POST", body: { code } });
      setSetup(null); setCodes(result.recovery_codes); await factor.load();
    }, setup?.ticket ? "Your new authenticator is in use. The old one no longer works." : "Authenticator enabled. Save the recovery codes securely.");
  }
  async function prove(code: string | null) {
    const kind = asking;
    const body = { code };
    if (kind === "replace") await change.run(async () => { setSetup(await api<Setup>("/v1/auth/mfa/replace", { method: "POST", body })); setAsking(""); });
    if (kind === "recovery-codes") await change.run(async () => {
      setCodes((await api<{ recovery_codes: string[] }>("/v1/auth/mfa/recovery-codes", { method: "POST", body })).recovery_codes);
      setAsking(""); await factor.load();
    }, "New recovery codes are ready. The old ones no longer work.");
    if (kind === "turn-off") await change.run(async () => {
      await api("/v1/auth/mfa/turn-off", { method: "POST", body }); setAsking(""); await factor.load(); await onUpdate();
    }, "The authenticator is off, and your other sessions are signed out.");
  }

  const questions = { replace: "Change authenticator", "recovery-codes": "Get new recovery codes", "turn-off": "Turn off" } as const;
  return <div className="t-block">
    <Outcome change={change} />
    <Alert error={factor.error} retry={factor.load} />
    {status?.recovery && <div className="t-warning" role="alert"><p><strong>Someone started account recovery.</strong> It could remove your authenticator from {dateTime(status.recovery.ready_at)}. If this was not you, stop it.</p>
      <button type="button" className="button primary" disabled={change.busy}
        onClick={() => void change.run(async () => { await api("/v1/auth/mfa/recovery", { method: "DELETE" }); await factor.load(); }, "Account recovery is stopped.")}>Stop it</button></div>}
    <div className="t-row"><div><strong>Authenticator app</strong>
      <span>{!status ? "Checking…" : status.enabled ? `On since ${dateTime(status.enabled_at || "")} · ${status.recovery_codes_left} recovery codes left` : "Off. A code from your phone keeps others out, even with your password."}</span></div>
      {status && !status.enabled && !setup && <button type="button" className="button secondary" disabled={change.busy}
        onClick={() => void change.run(async () => { setCodes([]); setSetup(await api<Setup>("/v1/auth/mfa/enroll", { method: "POST" })); })}>Set up authenticator</button>}
    </div>
    {status?.enabled && status.recovery_codes_left !== null && status.recovery_codes_left <= 2 && !codes.length &&
      <p className="t-warning">Only {status.recovery_codes_left} recovery {status.recovery_codes_left === 1 ? "code is" : "codes are"} left. Get new ones before you need them.</p>}
    {status?.enabled && !setup && !codes.length && (asking
      ? <CodeForm key={asking} label="Code from your authenticator, or a recovery code" action={questions[asking]} busy={change.busy} onSubmit={prove}>
          {status.passkey_can_reset && asking !== "recovery-codes" && <button type="button" className="button secondary" disabled={change.busy} onClick={() => void prove(null)}>Use my passkey sign-in</button>}
          <button type="button" className="button secondary" onClick={() => setAsking("")}>Not now</button></CodeForm>
      : <div className="button-row">{(Object.keys(questions) as (keyof typeof questions)[]).map(kind =>
          <button type="button" className="button secondary" key={kind} onClick={() => { change.setNotice(""); setAsking(kind); }}>{questions[kind]}</button>)}</div>)}
    {setup && <SetupSteps setup={setup} busy={change.busy} copy={copy} onCode={confirm} onCancel={() => setSetup(null)} />}
    {codes.length > 0 && <RecoveryCodes codes={codes} copy={copy} onDone={() => { setCodes([]); void onUpdate(); }} />}
  </div>;
}

/** Under the code box at sign-in, for someone whose authenticator is gone. */
export function LostAuthenticator({ onSignedIn, onStartOver }: { onSignedIn: () => Promise<void>; onStartOver: () => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const factor = useFactor();
  const change = useChange();
  const status = factor.status;
  if (!open) return <button type="button" className="text-button t-lost" onClick={() => setOpen(true)}>I can’t use my authenticator</button>;
  return <section className="t-page t-lost-panel" aria-label="Recover your account">
    <Outcome change={change} />
    <Alert error={factor.error} retry={factor.load} />
    <p><strong>Recovery code:</strong> enter one in the box above. Each code works once.</p>
    {status?.has_passkey && <div><p><strong>Passkey:</strong> it can remove the lost authenticator right away.</p>
      <button type="button" className="button secondary" disabled={change.busy} onClick={() => void change.run(async () => {
        if (!status.passkey_can_reset) await signInWithPasskey();
        await api("/v1/auth/mfa/turn-off", { method: "POST", body: {} });
        await onSignedIn();
      })}>Remove it with my passkey</button></div>}
    {status && (!status.recovery ? <div><p><strong>Neither:</strong> your email can do it after 3 days. We write to you when it starts, and anyone who still has the authenticator can stop it.</p>
      {status.mailbox_proved
        ? <button type="button" className="button secondary" disabled={change.busy} onClick={() => void change.run(async () => { await api("/v1/auth/mfa/recovery", { method: "POST" }); await factor.load(); })}>Start account recovery</button>
        : <button type="button" className="button secondary" disabled={change.busy} onClick={() => void onStartOver()}>Sign in with an email code first</button>}</div>
      : status.recovery.ready ? <div><p><strong>The wait is over.</strong> Remove the lost authenticator before {dateTime(status.recovery.expires_at)}.</p>
        {status.mailbox_proved
          ? <button type="button" className="button primary" disabled={change.busy} onClick={() => void change.run(async () => { await api("/v1/auth/mfa/recovery/finish", { method: "POST" }); await onSignedIn(); })}>Remove it and continue</button>
          : <button type="button" className="button secondary" onClick={() => void onStartOver()}>Sign in with an email code first</button>}</div>
        : <p role="status"><strong>Account recovery has started.</strong> Come back after {dateTime(status.recovery.ready_at)} and sign in with an email code to finish it.</p>)}
  </section>;
}

/** Shown instead of the workspace when this deployment asks owners for a second sign-in step. */
export function SecondFactorGate({ session, business, onUpdate, onSwitch, onSignOut }: {
  session: Session; business: string; onUpdate: () => Promise<void>; onSwitch: () => void; onSignOut: () => Promise<void>;
}) {
  const change = useChange();
  const factor = useFactor();
  return <main className="onboarding-page"><Brand /><div className="onboarding-card t-page">
    <h1>Protect {business || "your business"} first.</h1>
    <p>Owners approve spending here, so signing in takes a second step. Pick one. It takes about a minute.</p>
    <Outcome change={change} />
    <section className="t-choice" aria-label="Passkey"><h2>Passkey</h2><p>Your fingerprint, face or device PIN.</p>
      <PasskeySettings onEnrolled={factor.load} />
      {factor.status?.has_passkey && <button type="button" className="button primary" disabled={change.busy}
        onClick={() => void change.run(async () => { await signInWithPasskey(); await api(`/v1/organizations/${session.active_organization_id}/select`, { method: "POST" }); await onUpdate(); })}>Continue with my passkey</button>}
    </section>
    <section className="t-choice" aria-label="Authenticator app">
      <AuthenticatorSettings onUpdate={onUpdate} /></section>
    <div className="button-row"><button type="button" className="text-button" onClick={onSwitch}>Switch business</button>
      <button type="button" className="text-button" onClick={() => void onSignOut()}>Sign out</button></div>
  </div></main>;
}

/** Opened from the warning email. It needs no sign-in, because it can only stop a recovery. */
export function StopRecovery() {
  const change = useChange();
  const [result, setResult] = useState("");
  async function stop() {
    await change.run(async () => {
      const token = new URLSearchParams(window.location.search).get("token") || "";
      setResult((await api<{ status: string }>("/v1/auth/mfa/recovery/stop", { method: "POST", body: { token } })).status);
    });
  }
  return <main className="onboarding-page"><Brand /><div className="onboarding-card t-page">
    <h1>{result ? "Account recovery" : "Stop account recovery?"}</h1>
    <Outcome change={change} />
    {result === "stopped" ? <p role="status">It is stopped, and your authenticator stays. Someone could read your mailbox, so change your email password too.</p>
      : result ? <p role="status">This recovery was already closed. If your authenticator was removed and that was not you, sign in with an email code, end your other sessions and set it up again.</p>
      : <><p>Someone asked to remove the authenticator from your Gluons account. If that was not you, stop it.</p>
        <button type="button" className="button primary wide" disabled={change.busy} onClick={() => void stop()}>Stop it</button></>}
    <Link className="text-button" href="/login">Go to sign in</Link>
  </div></main>;
}
