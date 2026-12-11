import { useEffect, useState, type ReactNode } from "react";
import { StateLabel } from "../../components/StateLabel";
import { Alert, Anchor, Group, Loader, Paper, Stack, Text, Title } from "@mantine/core";
import { IconBrandGithub } from "@tabler/icons-react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../../api";
import { ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { ActionButton } from "../../components/ActionButton";
import { ActionMultiSelect } from "../../components/ActionMultiSelect";
import { Refreshing } from "../../components/Refreshing";
import { Details } from "../../components/Said";
import { anyUnsaved } from "../../components/UnsavedChanges";
import { useAction, type Run } from "../../action";
import { useData } from "../../data";

// Where the operator was when they pressed Connect, kept across the trip to GitHub and back.
const RETURN_TO = "mh:github-return-to";

// What to do about a read that failed. The store reads it again on its own after a while.
const RELOAD = <Text size="xs">Reload the page to try again.</Text>;

// Sends the browser to GitHub to sign in and consent, or to give a permission the connection lacks. GitHub sends
// it back to /github/connected, which goes on to where the operator was. Every button that leaves for GitHub runs
// this, so none throws away what a person typed: while an editor on the page holds something unsaved (a New goal
// form), GitHub opens in a new tab and this page stays as it is. That tab lands on Settings once connected, and
// this page hears of the new connection from the store (an "account" change).
export async function startConnect(run: Run): Promise<void> {
  const tab = anyUnsaved() ? newTab() : null;
  let url: string;
  try {
    ({ url } = await run(api.githubConnect()));
  } catch (err) {
    tab?.close();
    throw err;
  }
  if (tab) {
    tab.location.href = url;
    return;
  }
  try {
    window.sessionStorage.setItem(RETURN_TO, window.location.pathname + window.location.search);
  } catch {
    // With no session storage the operator lands on Settings after connecting.
  }
  window.location.assign(url);
}

// A new, empty tab, opened at the press so the browser counts it as the person's own and does not block it. GitHub
// is loaded into it once the address is known. Null when the browser blocks it all the same: the page then moves
// to GitHub, and the browser's leave warning still asks first.
function newTab(): Window | null {
  // Some browsers copy this tab's session storage into the new one: with no place kept, it lands on Settings,
  // which shows the connection.
  forgetReturn();
  const tab = window.open("", "_blank");
  // GitHub's page gets no hold on this one.
  if (tab) tab.opener = null;
  return tab;
}

// The one button that connects the operator's GitHub account, wherever the console needs it. label: what it
// says, "Connect GitHub" unless the connection is broken.
export function ConnectButton({ label = "Connect GitHub", size = "sm" }: { label?: string; size?: "xs" | "sm" }) {
  return (
    <Group>
      <ActionButton size={size} leftSection={<IconBrandGithub size={16} />} doing="Connecting…" run={startConnect}>
        {label}
      </ActionButton>
    </Group>
  );
}

// The operator's GitHub connection, on their Settings page: who they are connected as, and the way to connect,
// reconnect or disconnect. A goal they create acts with what this account can reach on GitHub.
export function GitHubSection() {
  const { data: found, error, refreshing } = useData(api.githubConnection());
  return (
    <Paper p="md" withBorder maw={720} mb="lg" id="github" data-testid="github-section">
      <Group gap="xs" mb="sm">
        <Title order={2} size="h4">GitHub</Title>
        <Refreshing on={refreshing} />
      </Group>
      <Text size="sm" c="dimmed" mb="md">A goal you create works in any repo you can push to.</Text>
      <ErrorAlert error={error} remedy={RELOAD} />
      {!found && !error && <Loader size="sm" />}
      {found && !found.enabled && <Alert color="gray" variant="light">{found.why_off}</Alert>}
      {found?.enabled && found.state === "none" && <ConnectButton />}
      {found?.enabled && found.state === "broken" && (
        <Stack gap="xs">
          <Text size="sm">GitHub no longer accepts the connection as <b>{found.login}</b>. Your goals will stop the next time they need GitHub, until you reconnect.</Text>
          <ConnectButton label="Reconnect GitHub" />
        </Stack>
      )}
      {found?.connected && (
        <Stack gap="md">
          <Group justify="space-between" wrap="wrap" gap="sm">
            <Group gap="xs">
              <IconBrandGithub size={18} />
              <Text size="sm">Connected as <b>{found.login}</b></Text>
              <StateLabel state="good">Connected</StateLabel>
            </Group>
            <ActionButton size="xs" variant="default" color="red" doing="Disconnecting…" run={(run) => run(api.githubDisconnect())}>Disconnect</ActionButton>
          </Group>
          {found.workflows === false && (
            <Group gap="sm">
              <Text size="sm">To let Muxxy change workflow files, reconnect GitHub. Before Muxxy pushes such a change, you check it at Chill and Standard, and another model checks it at Assertive and YOLO.</Text>
              <ConnectButton label="Reconnect GitHub" />
            </Group>
          )}
          <Owners chosen={found.owners} />
        </Stack>
      )}
    </Paper>
  );
}

// Which accounts and organizations Muxxy uses, picked from the ones the connection reaches. None picked: all.
// Each change saves at once, and the connection's read shows what was saved.
function Owners({ chosen }: { chosen: string[] }) {
  const { data: reach, error, loading } = useData(api.githubReachable());
  const all = reach?.owners ?? [];
  // While the accounts are read, the field shows what is saved and waits; an error leaves it usable.
  const used = all.filter((o) => chosen.length === 0 || chosen.includes(o.name)).reduce((sum, o) => sum + o.repos, 0);
  // A saved name the connection no longer reaches stays in the list, marked, so it can be removed.
  const gone = chosen.filter((name) => reach !== null && !all.some((o) => o.name === name));
  return (
    <Stack gap={6} data-testid="github-owners">
      <ActionMultiSelect
        label="Accounts and organizations Muxxy uses"
        description={reach ? `You can use ${used} ${used === 1 ? "repo" : "repos"} in Muxxy. Leave this empty to use every account you can reach.` : "Loading your accounts and organizations."}
        placeholder={chosen.length === 0 ? "All you can reach" : undefined}
        data={[...all.map((o) => ({ value: o.name, label: `${o.name} (${o.repos})` })), ...gone.map((name) => ({ value: name, label: `${name} (no longer available)` }))]}
        value={chosen}
        onCommit={(owners, run) => run(api.githubChooseOwners(owners))}
        hint="Each change saves as you make it."
        disabled={loading}
        searchable
        clearable
        nothingFoundMessage="No account or organization by that name."
        maw={520}
      />
      <ErrorAlert error={error} remedy={RELOAD} />
    </Stack>
  );
}

// Where the operator was when they pressed Connect, or Settings when it was not kept.
function returnAddress(): string {
  try {
    return window.sessionStorage.getItem(RETURN_TO) || "/settings";
  } catch {
    // No session storage: Settings shows the connection.
    return "/settings";
  }
}

// Forgets where to go back to, once the connection's outcome is known.
function forgetReturn(): void {
  try {
    window.sessionStorage.removeItem(RETURN_TO);
  } catch {
    // No session storage: nothing was kept.
  }
}

// Where GitHub sends the browser back after the operator consents: the code and state are handed to the
// service with the console's own session, so the connection is this operator's. Then on to where they were.
export function GitHubConnected() {
  usePageTitle("Connecting GitHub");
  const [search] = useSearchParams();
  const navigate = useNavigate();
  const action = useAction();
  const code = search.get("code");
  const state = search.get("state");
  const refused = search.get("error_description") ?? search.get("error");
  // Kept until the outcome is known, so a page that is reloaded still goes back to where the operator was.
  const [back] = useState(returnAddress);
  // The page's one send, made as it opens: busy from then until the connection is saved.
  useEffect(() => {
    if (!code || !state) return;
    void action.act(async (run) => {
      await run(api.githubFinish(code, state));
      forgetReturn();
      navigate(back, { replace: true });
    });
  }, [code, state, navigate, action.act, back]);
  // With no answer the service may have saved the connection all the same: the page reads it before it offers
  // another try.
  const failed = action.failed;
  const unanswered = failed !== null && !failed.answered;
  const connection = useData(unanswered ? api.githubConnection() : null);
  const found = unanswered ? connection.data : null;
  const connected = found?.state === "connected";
  useEffect(() => {
    if (connected) forgetReturn();
  }, [connected]);

  let shown;
  if (refused || !code || !state) {
    const why = refused ? `GitHub did not connect: ${refused}.` : "This link holds no GitHub connection to finish. Press Connect GitHub to start again.";
    shown = <TryAgain why={why} />;
  } else if (failed && unanswered && connection.loading) {
    shown = <Group gap="sm" aria-busy="true"><Loader size="sm" /><Text size="sm">Checking whether GitHub connected.</Text></Group>;
  } else if (failed && connected) {
    shown = (
      <Stack gap="sm" maw={720} data-testid="github-connected-anyway">
        <Group gap="xs">
          <Text size="sm">GitHub is connected as <b>{found.login}</b>.</Text>
          <StateLabel state="good">Connected</StateLabel>
        </Group>
        <Anchor component={Link} to={back} replace size="sm">Go back to where you were</Anchor>
      </Stack>
    );
  } else if (failed) {
    const now = !unanswered ? null : found ? (found.state === "broken" ? "GitHub no longer accepts your connection." : "GitHub is not connected.") : "Muxxy could not check your GitHub connection. Open Settings to see it.";
    shown = (
      <TryAgain why={failed.said}>
        {failed.more && <Details>{failed.more}</Details>}
        <Text size="xs">{failed.next}</Text>
        {now && <Text size="xs">{now}</Text>}
      </TryAgain>
    );
  } else {
    shown = <Group gap="sm" aria-busy={action.busy || undefined}><Loader size="sm" /><Text size="sm">Finishing the connection.</Text></Group>;
  }
  return (
    <>
      <PageHeader title="Connecting GitHub" />
      {shown}
    </>
  );
}

// Why the connection was not made, what to do next, and the button that starts again.
function TryAgain({ why, children }: { why: string; children?: ReactNode }) {
  return (
    <Stack gap="sm" maw={720}>
      <ErrorAlert error={why} remedy={<Stack gap={4}>{children}<Text size="xs">Press Connect GitHub to try again.</Text></Stack>} />
      <ConnectButton label="Connect GitHub" />
      <Anchor component={Link} to="/settings" size="sm">Back to Settings</Anchor>
    </Stack>
  );
}
