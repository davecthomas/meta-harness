import { useEffect, useRef, useState } from "react";
import { Group, Loader, Paper, Stack, Text, Title, VisuallyHidden } from "@mantine/core";
import { Splash } from "../../brand/Splash";
import { Footer } from "../../components/Footer";
import { ErrorAlert, usePageTitle } from "../../components/ui";
import { api, ApiError } from "../../api";
import { SIGNED_OUT } from "../../client";
import { Failed } from "../../components/Failed";
import { useAction, type Run } from "../../action";
import { useData } from "../../data";
import { Notice } from "../../components/Notice";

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
  const config = useData(api.authConfig());
  const clientId = config.data?.google_client_id;
  // Google's own script, loaded once the console says which client to sign in with.
  const [failed, setFailed] = useState<Error | null>(null);
  const [ready, setReady] = useState(false);
  // Google's button calls back with a token: the press is carried out here, busy until the console has read who
  // signed in.
  const action = useAction();
  const signedIn = useRef(onSignedIn);
  signedIn.current = onSignedIn;

  useEffect(() => {
    if (!clientId) return;
    let live = true;
    loadGoogle()
      .then((google) => {
        if (!live || !button.current) return;
        google.initialize({
          client_id: clientId,
          callback: ({ credential }) =>
            void action.act(async (run) => {
              const me = await run(api.signIn(credential));
              signedIn.current(me.identity);
            }),
        });
        google.renderButton(button.current, { theme: "outline", size: "large", text: "signin_with", shape: "pill" });
        setReady(true);
      })
      .catch((err) => live && setFailed(err instanceof Error ? err : new Error(String(err))));
    return () => {
      live = false;
    };
  }, [clientId, action.act]);

  const notSetUp = config.data && !clientId ? "Google sign-in is not set up for this console. Ask your sysadmin to set it up." : null;
  const error = failed ?? notSetUp ?? (config.data ? null : config.error);
  const running = config.data?.version ? { version: config.data.version, commit: config.data.commit ?? null } : null;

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
            <Notice tone="warning" title="Your session ended" w="100%" data-testid="session-ended" action={{ none: "beside" }}>
              Sessions last 36 hours. Sign in again and you come back to the page you were on.
            </Notice>
          )}
          <Text c="dimmed" size="sm" ta="center">
            Sign in with the Google account on the console's access list.
          </Text>
          {!ready && !error && <Loader size="sm" />}
          <div ref={button} data-testid="google-sign-in" aria-busy={action.busy || undefined} />
          {action.busy && (
            <Group gap="xs" data-testid="signing-in">
              <Loader size="xs" />
              <Text size="sm">Signing in…</Text>
            </Group>
          )}
          {action.failed && <Failed failure={action.failed} />}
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

// Signs out, and opens the console again from its first page, which then asks who is signing in. For a control
// built on useAction: a failure shows beside it, and the person stays signed in.
export async function signOut(run: Run): Promise<void> {
  window.google?.accounts.id.disableAutoSelect();
  await run(api.signOut());
  window.dispatchEvent(new CustomEvent(SIGNED_OUT, { detail: "logout" }));
  window.location.assign("/");
}
