import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useCallback, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, workManager } from "../api";
import type { Workspace as WorkspaceRecord } from "../api";
import { Alert } from "../bbb/components/Alert/Alert";
import { Button } from "../bbb/components/Button/Button";
import { TextField } from "../bbb/components/TextField/TextField";
import { ThemeProvider } from "../bbb/components/ThemeProvider/ThemeProvider";
import { ToastRegion } from "../bbb/components/Toast/ToastRegion";
import { Icon } from "../bbb/components/Icon/Icon";
import { workManagerBrand } from "./brand";
import { usePreference } from "./preferences";
import { toastQueue } from "../shared/toast";
import { Workspace } from "./Workspace";
import type { Appearance } from "./Workspace";

interface Session {
  credential: string;
  workspaces: WorkspaceRecord[];
}

function SignIn({
  onConnect,
  notice,
}: {
  onConnect: (session: Session) => void;
  notice: string;
}) {
  const [credential, setCredential] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>("");

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const token = credential.trim();
    if (!token || busy) return;
    setBusy(true);
    setError("");
    try {
      const workspaces = await workManager(token).listWorkspaces();
      onConnect({ credential: token, workspaces });
    } catch (failure) {
      setError(
        failure instanceof ApiError && failure.status === 401
          ? "This credential was rejected. Check it and try again."
          : failure instanceof ApiError
            ? failure.message
            : "Could not reach Work Manager. Check the server and try again.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="sign-in">
      <section className="sign-in-card" aria-labelledby="sign-in-title">
        <div className="sign-in-mark" aria-hidden="true">
          <Icon name="layers" />
        </div>
        <h1 id="sign-in-title">Work Manager</h1>
        <p className="muted">
          Enter an access credential to open your workspaces.
        </p>
        {notice && <Alert title="Signed out" tone="info">{notice}</Alert>}
        {error && (
          <Alert title="Sign in failed" tone="danger">
            {error}
          </Alert>
        )}
        <form className="stack" onSubmit={connect}>
          <TextField
            label="Access credential"
            name="credential"
            type="password"
            value={credential}
            onChange={(event) => setCredential(event.target.value)}
            required
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            disabled={busy}
          />
          <Button type="submit" variant="primary" disabled={busy || !credential.trim()}>
            {busy ? "Signing in…" : "Sign in"}
          </Button>
        </form>
        <p className="muted small">
          Need a credential? Ask the administrator of this Work Manager
          installation.
        </p>
      </section>
    </main>
  );
}

function ConnectedApp({
  session,
  appearance,
  onSignOut,
}: {
  session: Session;
  appearance: Appearance;
  onSignOut: (message?: string) => void;
}) {
  const [queries] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { retry: false, staleTime: 20_000, refetchOnWindowFocus: false },
        },
      }),
  );
  const signOut = useCallback(
    (message?: string) => {
      queries.clear();
      onSignOut(message);
    },
    [onSignOut, queries],
  );
  const api = useMemo(
    () =>
      workManager(session.credential, () =>
        signOut("Your credential is no longer valid. Sign in again."),
      ),
    [session, signOut],
  );
  return (
    <QueryClientProvider client={queries}>
      <Workspace
        api={api}
        workspaces={session.workspaces}
        appearance={appearance}
        onSignOut={() => signOut()}
      />
    </QueryClientProvider>
  );
}

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [notice, setNotice] = useState("");
  const currentSession = useRef<Session | null>(null);
  const [mode, onMode] = usePreference("mode", ["system", "light", "dark"] as const, "system");
  const [density, onDensity] = usePreference("density", ["comfortable", "compact"] as const, "comfortable");

  return (
    <ThemeProvider className="app-root" brand={workManagerBrand} mode={mode} density={density} locale="en-US">
      {session === null ? (
        <SignIn
          notice={notice}
          onConnect={(connected) => {
            setNotice("");
            currentSession.current = connected;
            setSession(connected);
          }}
        />
      ) : (
        <ConnectedApp
          session={session}
          appearance={{ mode, density, onMode, onDensity }}
          onSignOut={(message = "") => {
            if (currentSession.current !== session) return;
            currentSession.current = null;
            setNotice(message);
            setSession(null);
          }}
        />
      )}
      <ToastRegion queue={toastQueue} />
    </ThemeProvider>
  );
}
