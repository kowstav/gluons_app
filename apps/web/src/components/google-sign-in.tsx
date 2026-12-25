"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Outcome, useChange } from "./second-factor";

const RETURN_KEY = "gluons.after-google";
const PROBLEMS: Record<string, string> = {
  GOOGLE_NOT_LINKED: "That Google account is not linked to Gluons yet. Sign in with an email code, then add Google under Team & security.",
  GOOGLE_DECLINED: "You stopped at Google. Nothing changed.",
  IDENTITY_LINK_INVALID: "That Google account could not be linked. It may already belong to another Gluons account.",
  SIGN_IN_AGAIN: "Sign in again first, then add Google within ten minutes.",
  GOOGLE_IDENTITY_UNAVAILABLE: "Google did not answer. Try again in a moment.",
};

/** What Google sign-in reported in the address, in words. The address is cleaned so a reload does not repeat it. */
export type GoogleResult = { done: string; problem: string };
export function useGoogleResult(): GoogleResult {
  const [result, setResult] = useState<GoogleResult>({ done: "", problem: "" });
  useEffect(() => {
    const url = new URL(window.location.href);
    const done = url.searchParams.get("google") || "", code = url.searchParams.get("google_error") || "";
    if (!done && !code) return;
    url.searchParams.delete("google"); url.searchParams.delete("google_error");
    window.history.replaceState(null, "", url.pathname + url.search);
    setResult({ done, problem: code ? PROBLEMS[code] || "That sign-in attempt is no longer valid. Start again." : "" });
  }, []);
  return result;
}

/** The page someone was on before going to Google, such as an invitation or an assistant's consent page. */
export function pageBeforeGoogle(): string | null {
  const saved = window.sessionStorage.getItem(RETURN_KEY);
  window.sessionStorage.removeItem(RETURN_KEY);
  return saved && /^\/(?!\/)/.test(saved) ? saved : null;
}

export function GoogleSignInButton({ disabled }: { disabled: boolean }) {
  const [available, setAvailable] = useState(false);
  const change = useChange();
  useEffect(() => { api<{ available: boolean }>("/v1/auth/google").then(value => setAvailable(value.available)).catch(() => undefined); }, []);
  if (!available) return null;
  return <><Outcome change={change} /><button type="button" className="text-button" disabled={disabled || change.busy} onClick={() => void change.run(async () => {
    const { authorization_url } = await api<{ authorization_url: string }>("/v1/auth/google/start", { method: "POST" });
    if (window.location.pathname === "/login") window.sessionStorage.removeItem(RETURN_KEY);
    else window.sessionStorage.setItem(RETURN_KEY, window.location.pathname + window.location.search);
    window.location.assign(authorization_url);
  })}>Continue with Google</button></>;
}

/** Add or remove Google as a way to sign in. It never gives Gluons access to mail or files. */
export function GoogleSettings({ result }: { result: GoogleResult }) {
  const [state, setState] = useState<{ available: boolean; link: { linked_at: string; last_used_at: string | null } | null } | null>(null);
  const change = useChange();
  const load = useCallback(async () => { try { setState(await api("/v1/auth/google/link")); } catch { setState(null); } }, []);
  useEffect(() => { void load(); }, [load]);
  if (!state || (!state.available && !state.link)) return null;
  const day = (value: string) => new Date(value).toLocaleDateString(undefined, { dateStyle: "medium" });
  return <div className="t-block">
    {result.done === "linked" && <p className="t-done" role="status">You can now sign in with Google.</p>}
    {result.problem && <p className="error-box" role="alert">{result.problem}</p>}
    <Outcome change={change} />
    <div className="t-row"><div><strong>Google</strong><span>{state.link
      ? `Added ${day(state.link.linked_at)}${state.link.last_used_at ? ` · last used ${day(state.link.last_used_at)}` : ""}`
      : "Sign in with your Google account. It shares your name and email only, never your mail."}</span></div>
      {state.link
        ? <button type="button" className="button secondary" disabled={change.busy} onClick={() => void change.run(async () => { await api("/v1/auth/google/link", { method: "DELETE" }); await load(); }, "Google can no longer sign in to this account.")}>Remove Google</button>
        : <button type="button" className="button secondary" disabled={change.busy} onClick={() => void change.run(async () => {
            window.location.assign((await api<{ authorization_url: string }>("/v1/auth/google/link", { method: "POST" })).authorization_url);
          })}>Add Google</button>}
    </div>
  </div>;
}
