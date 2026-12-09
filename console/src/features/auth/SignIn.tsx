import { useEffect, useRef, useState } from "react";
import { Alert, Loader, Paper, Stack, Text, Title, VisuallyHidden } from "@mantine/core";
import { Splash } from "../../brand/Splash";
import { Footer } from "../../components/Footer";
import { ErrorAlert, usePageTitle } from "../../components/ui";
import { api, ApiError } from "../../api";
import { notMoved } from "../../client";
import { notMovedSend } from "../../action";

// Google Identity Services: Google's sign-in button, which hands this page an ID token for the console's
// OAuth client. The edge verifies the token and sets the session (src/meta_harness/edge/app.py).
const GIS_SCRIPT = "https://accounts.google.com/gsi/client";

interface GoogleId {
  initialize(options: { client_id: string; callback: (r: { credential: string }) => void; ux_mode?: string }): void;
  renderButton(element: HTMLElement, options: Record<string, unknown>): void;
  disableAutoSelect(): void;
}

declare global {
  interface Window {
    google?: { accounts: { id: GoogleId } };
  }
}

function loadGoogle(): Promise<GoogleId> {
  if (window.google) return Promise.resolve(window.google.accounts.id);
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = GIS_SCRIPT;
    script.async = true;
    script.onload = () => (window.google ? resolve(window.google.accounts.id) : reject(new ApiError(0, "Google sign-in did not load. Reload the page to try again.")));
    script.onerror = () => reject(new ApiError(0, "Google sign-in did not load. Reload the page to try again."));
    document.head.appendChild(script);
  });
}

// expired: the session ended while the console was open (sessions last 36 hours), so the screen says why.
export function SignIn({ onSignedIn, expired = false }: { onSignedIn: (identity: string) => void; expired?: boolean }) {
  usePageTitle("Sign in");
  const button = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<Error | null>(null);
  const [ready, setReady] = useState(false);
  const [running, setRunning] = useState<{ version: string; commit: string | null } | null>(null);

  useEffect(() => {
    let live = true;
    notMoved(api
      .authConfig())
      .then(async ({ google_client_id, version, commit }) => {
        if (live && version) setRunning({ version, commit: commit ?? null });
        if (!google_client_id) throw new ApiError(0, "Google sign-in is not set up for this console. Ask your sysadmin to set it up.");
        const google = await loadGoogle();
        if (!live || !button.current) return;
        google.initialize({
          client_id: google_client_id,
          callback: ({ credential }) =>
            notMovedSend(api.signIn(credential)).then(
              (me) => onSignedIn(me.identity),
              (err) => setError(err instanceof Error ? err : new Error(String(err))),
            ),
        });
        google.renderButton(button.current, { theme: "outline", size: "large", text: "signin_with", shape: "pill" });
        setReady(true);
      })
      .catch((err) => live && setError(err instanceof Error ? err : new Error(String(err))));
    return () => {
      live = false;
    };
  }, [onSignedIn]);

  return (
    // The splash names the product, above the card. The card is there from the first paint: the splash plays
    // beside it and never holds sign-in back. The footer comes after, with the version from /auth/config: /v1/version needs a session.
    <>
    <Stack align="center" justify="center" gap="md" mih="70vh" py="lg">
      <Splash where="sign-in" />
      <VisuallyHidden><Title order={1}>Sign in to Muxxy</Title></VisuallyHidden>
      <Paper withBorder radius="lg" p="xl" w={380} maw="92vw">
        <Stack align="center" gap="md">
          {expired && (
            <Alert color="yellow" title="Your session ended" w="100%" data-testid="session-ended">
              Sessions last 36 hours. Sign in again and you come back to the page you were on.
            </Alert>
          )}
          <Text c="dimmed" size="sm" ta="center">
            Sign in with the Google account on the console's access list.
          </Text>
          {!ready && !error && <Loader size="sm" />}
          <div ref={button} data-testid="google-sign-in" />
          {error && (
            <div style={{ width: "100%" }}>
              <ErrorAlert error={error} />
            </div>
          )}
        </Stack>
      </Paper>
    </Stack>
    <Footer version={false} running={running} />
    </>
  );
}

export function signOut() {
  window.google?.accounts.id.disableAutoSelect();
  return notMovedSend(api.signOut()).finally(() => window.location.assign("/"));
}
