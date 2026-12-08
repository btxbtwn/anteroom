import React, { useState } from "react";
import type { SupabaseClient } from "@supabase/supabase-js";
import { EyeIcon, EyeOffIcon } from "lucide-react";
import { HOSTED_ORIGIN, useMacApp } from "../lib/macApp";
import { authErrorMessage, type AuthAction } from "./authMessages";

type Mode = "sign_in" | "create_account" | "reset" | "check_email";
const MIN_PASSWORD = 8;

/** Opens the reset form when the Mac app sends the seller here to reset in their browser. */
const RESET_PATH = "/?forgot-password";

export const SIGN_IN_INTRO = "One account for your listings on the web, on iPhone and on desktop.";

function PasswordInput({
  id,
  value,
  onChange,
  disabled,
  autoComplete,
  minLength,
}: {
  id: string;
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
  autoComplete: string;
  minLength?: number;
}) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="password-field relative flex items-center">
      <input
        id={id}
        type={visible ? "text" : "password"}
        required
        minLength={minLength}
        autoComplete={autoComplete}
        value={value}
        onChange={event => onChange(event.target.value)}
        disabled={disabled}
        className="w-full pe-10"
      />
      <button
        type="button"
        className="password-toggle absolute right-2 inline-flex size-7 items-center justify-center rounded-md text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        aria-label={visible ? "Hide characters" : "Show characters"}
        aria-pressed={visible}
        onClick={() => setVisible((prev) => !prev)}
      >
        {visible ? <EyeOffIcon className="size-4" aria-hidden="true" /> : <EyeIcon className="size-4" aria-hidden="true" />}
      </button>
    </div>
  );
}

export function SignIn({ client, notice, sandbox }: { client: SupabaseClient; notice?: string; sandbox?: boolean }) {
  const mac = useMacApp();
  const [mode, setMode] = useState<Mode>(() => {
    const params = new URLSearchParams(window.location.search);
    return params.has("forgot-password") ? "reset" : params.has("create-account") ? "create_account" : "sign_in";
  });
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [sent, setSent] = useState("");
  const [canResendConfirmation, setCanResendConfirmation] = useState(false);

  function switchTo(next: Mode) { setMode(next); setError(""); setSent(""); setPassword(""); setCanResendConfirmation(false); }

  async function run(action: AuthAction, request: () => Promise<{ error: unknown }>, onDone?: () => void) {
    setPending(true); setError(""); setSent("");
    try {
      const { error } = await request();
      if (error) {
        const authError = error as { code?: string; message?: string; name?: string };
        if (action === "sign_in" && authError.code === "email_not_confirmed") setCanResendConfirmation(true);
        setError(authErrorMessage(action, authError));
      } else {
        onDone?.();
      }
    } catch { setError(authErrorMessage(action, { name: "AuthRetryableFetchError" })); }
    finally { setPending(false); }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (mode === "sign_in") {
      void run("sign_in", () => client.auth.signInWithPassword({ email, password }));
    } else if (mode === "create_account") {
      void run("create_account", async () => {
        const result = await client.auth.signUp({ email, password, options: { emailRedirectTo: window.location.origin } });
        // With email confirmation on, Supabase answers without a session.
        if (!result.error && !result.data.session) {
          setCanResendConfirmation(true);
          setPassword("");
          setMode("check_email");
        }
        return result;
      });
    } else if (mode === "reset") {
      void run("reset", () => client.auth.resetPasswordForEmail(email, { redirectTo: window.location.origin }),
        () => setSent(`If ${email} has an account, we sent it a link to set a new password. Open it in this browser.`));
    }
  }

  function resendConfirmation() {
    const address = email.trim();
    if (!address || pending) return;
    void run(
      "resend",
      () => client.auth.resend({ type: "signup", email: address, options: { emailRedirectTo: window.location.origin } }),
      () => setSent(`We sent another confirmation link to ${address}. Open it, then sign in here with your password.`),
    );
  }

  if (mode === "check_email") {
    return (
      <div className="cloud-auth h-full overflow-y-auto">
        <main className="sign-in">
          <div className="pywebview-drag-region cloud-drag" aria-hidden="true" />
          <h1>Check your email</h1>
          <p role="status">
            We sent a confirmation link to <strong>{email}</strong>. Open it to activate your account, then sign in with your password.
          </p>
          {sent && <p role="status">{sent}</p>}
          {error && <p role="alert" className="text-destructive-foreground">{error}</p>}
          <div className="mt-4 flex flex-col gap-2">
            <button type="button" className="primary" onClick={() => switchTo("sign_in")}>
              Back to sign in
            </button>
            <button type="button" className="link" disabled={pending || !email.trim()} onClick={resendConfirmation}>
              {pending ? "Sending…" : "Resend confirmation email"}
            </button>
          </div>
        </main>
      </div>
    );
  }

  const title = mode === "create_account" ? "Create your account" : mode === "reset" ? "Reset your password" : "Sign in";
  const button = mode === "create_account" ? "Create account" : mode === "reset" ? "Email me a reset link" : "Sign in";
  const busy = mode === "create_account" ? "Creating…" : mode === "reset" ? "Sending…" : "Signing in…";
  return (
    <div className="cloud-auth h-full overflow-y-auto">
      <main className="sign-in">
        <div className="pywebview-drag-region cloud-drag" aria-hidden="true" />
        <h1>{title}</h1>
        <p>{mode === "reset" ? "Enter your account’s email. We’ll send a link to choose a new password." : SIGN_IN_INTRO}</p>
        {sandbox && <p>Local sandbox: use alice@sandbox.test or bob@sandbox.test with the password <code>sandbox</code>.</p>}
        {notice && <p role="status">{notice}</p>}
        <form onSubmit={submit}>
          <label htmlFor="email">Email address</label>
          <input id="email" type="email" autoComplete="email" required value={email} onChange={event => setEmail(event.target.value)} disabled={pending} />
          {mode !== "reset" && <>
            <label htmlFor="password">Password</label>
            <PasswordInput
              id="password"
              value={password}
              onChange={setPassword}
              disabled={pending}
              minLength={mode === "create_account" ? MIN_PASSWORD : undefined}
              autoComplete={mode === "create_account" ? "new-password" : "current-password"}
            />
            {mode === "create_account" && <p className="hint">At least {MIN_PASSWORD} characters.</p>}
          </>}
          <button className="primary" disabled={pending}>{pending ? busy : button}</button>
        </form>
        {error && <p role="alert" className="text-destructive-foreground">{error}</p>}
        {sent && <p role="status">{sent}</p>}
        {mode === "sign_in" && canResendConfirmation && (
          <p>
            <button type="button" className="link" disabled={pending || !email.trim()} onClick={resendConfirmation}>
              Resend confirmation email
            </button>
          </p>
        )}
        <nav className="sign-in-links" aria-label="Account">
          {mode === "sign_in" && <>
            <button type="button" className="link" onClick={() => switchTo("create_account")}>Create an account</button>
            {mac
              // A reset link opens in the default browser, which must be the one that asked for it.
              ? <a className="link" href={`${HOSTED_ORIGIN}${RESET_PATH}`} target="_blank" rel="noreferrer">Forgot password? Reset it in your browser</a>
              : <button type="button" className="link" onClick={() => switchTo("reset")}>Forgot password?</button>}
          </>}
          {mode !== "sign_in" && <button type="button" className="link" onClick={() => switchTo("sign_in")}>Back to sign in</button>}
        </nav>
        {mac && <p className="hint">To go back to this Mac’s listings, choose Account › This Mac’s Listings in the menu bar.</p>}
        <p className="sign-in-legal">
          {mode === "create_account" ? "By creating an account, you agree to the " : null}
          <a href={mac ? `${HOSTED_ORIGIN}/terms` : "/terms"} target="_blank" rel="noreferrer">Terms</a>
          {mode === "create_account" ? " and " : " · "}
          <a href={mac ? `${HOSTED_ORIGIN}/privacy` : "/privacy"} target="_blank" rel="noreferrer">Privacy Policy</a>
          {mode === "create_account" ? "." : null}
        </p>
      </main>
    </div>
  );
}

/** After a reset link, the seller chooses a new password before the workspace opens. */
export function SetPassword({ client, onDone }: { client: SupabaseClient; onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setPending(true); setError("");
    try {
      const { error } = await client.auth.updateUser({ password });
      if (error) setError(authErrorMessage("new_password", error));
      else onDone();
    } catch { setError(authErrorMessage("new_password", { name: "AuthRetryableFetchError" })); }
    finally { setPending(false); }
  }
  return (
    <div className="cloud-auth h-full overflow-y-auto">
      <main className="sign-in">
        <div className="pywebview-drag-region cloud-drag" aria-hidden="true" />
        <h1>Choose a new password</h1>
        <form onSubmit={event => void submit(event)}>
          <label htmlFor="new-password">New password</label>
          <PasswordInput
            id="new-password"
            value={password}
            onChange={setPassword}
            disabled={pending}
            autoComplete="new-password"
            minLength={MIN_PASSWORD}
          />
          <p className="hint">At least {MIN_PASSWORD} characters.</p>
          <button className="primary" disabled={pending}>{pending ? "Saving…" : "Save password"}</button>
        </form>
        {error && <p role="alert" className="text-destructive-foreground">{error}</p>}
      </main>
    </div>
  );
}
