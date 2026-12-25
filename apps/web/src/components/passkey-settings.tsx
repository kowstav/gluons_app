"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { enrollPasskey } from "@/lib/passkeys";

type PasskeyStatus = { available: boolean; enrolled: boolean; recovery_available: boolean };

export default function PasskeySettings({ onEnrolled }: { onEnrolled?: () => Promise<void> }) {
  const [status, setStatus] = useState<PasskeyStatus | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void api<PasskeyStatus>("/v1/auth/passkey")
      .then(setStatus, (error: Error) => setFailure(error.message));
  }, []);

  async function addPasskey() {
    setBusy(true);
    setFailure(null);
    try {
      await enrollPasskey();
      setStatus(await api<PasskeyStatus>("/v1/auth/passkey"));
      await onEnrolled?.();
    } catch (error) {
      setFailure((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function recoverPasskey() {
    if (!window.confirm("Remove the saved passkey and sign out your other browser sessions?")) return;
    setBusy(true);
    setFailure(null);
    try {
      await api("/v1/auth/passkey/recover", { method: "POST" });
      setStatus(await api<PasskeyStatus>("/v1/auth/passkey"));
    } catch (error) {
      setFailure((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <div className="passkey-settings">
    {failure && <p className="error-box" role="alert">{failure}</p>}
    {status?.enrolled ? <>
      <p className="small-print" role="status">Passkey enrolled for sign-in and spending approvals.</p>
      {status.recovery_available
        ? <button className="button secondary" disabled={busy} onClick={() => void recoverPasskey()}>Remove lost passkey</button>
        : <p className="small-print">If you lost your passkey, sign in with a fresh email code to remove it.</p>}
    </>
      : status?.available && <button className="button secondary" disabled={busy} onClick={addPasskey}>Add a passkey</button>}
  </div>;
}
