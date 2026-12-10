import { useEffect, useState } from "react";
import { StateLabel } from "../../components/StateLabel";
import { Alert, Anchor, Group, Loader, MultiSelect, Paper, Stack, Text, Title } from "@mantine/core";
import { IconBrandGithub } from "@tabler/icons-react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../../api";
import { ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { ActionButton } from "../../components/ActionButton";
import { Failed } from "../../components/Failed";
import { Refreshing } from "../../components/Refreshing";
import { Details } from "../../components/Said";
import { useAction, type Run } from "../../action";
import { useData } from "../../data";

// Where the operator was when they pressed Connect, kept across the trip to GitHub and back.
const RETURN_TO = "mh:github-return-to";

// How long "Saved" shows after a change.
const SAVED_MS = 2500;

// What to do about a read that failed. The store reads it again on its own after a while.
const RELOAD = <Text size="xs">Reload the page to try again.</Text>;

// Sends the browser to GitHub to sign in and consent. GitHub sends it back to /github/connected.
export async function startConnect(run: Run): Promise<void> {
  const { url } = await run(api.githubConnect());
  try {
    window.sessionStorage.setItem(RETURN_TO, window.location.pathname + window.location.search);
  } catch {
    // With no session storage the operator lands on Settings after connecting.
  }
  window.location.assign(url);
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
  const action = useAction();
  // Says "Saved" for a moment after a change is taken: nothing else on the page shows it went through.
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (!saved) return;
    const timer = setTimeout(() => setSaved(false), SAVED_MS);
    return () => clearTimeout(timer);
  }, [saved]);
  const save = async (owners: string[]) => {
    setSaved(false);
    if (await action.act((run) => run(api.githubChooseOwners(owners)))) setSaved(true);
  };
  const all = reach?.owners ?? [];
  // While the accounts are read, the field shows what is saved and waits; an error leaves it usable.
  const used = all.filter((o) => chosen.length === 0 || chosen.includes(o.name)).reduce((sum, o) => sum + o.repos, 0);
  // A saved name the connection no longer reaches stays in the list, marked, so it can be removed.
  const gone = chosen.filter((name) => reach !== null && !all.some((o) => o.name === name));
  return (
    <Stack gap={6} data-testid="github-owners">
      <MultiSelect
        label="Accounts and organizations Muxxy uses"
        description={reach ? `You can use ${used} ${used === 1 ? "repo" : "repos"} in Muxxy. Leave this empty to use every account you can reach.` : "Loading your accounts and organizations."}
        placeholder={chosen.length === 0 ? "All you can reach" : undefined}
        data={[...all.map((o) => ({ value: o.name, label: `${o.name} (${o.repos})` })), ...gone.map((name) => ({ value: name, label: `${name} (no longer available)` }))]}
        value={chosen}
        onChange={(owners) => void save(owners)}
        disabled={action.busy || loading}
        aria-busy={action.busy || undefined}
        searchable
        clearable
        nothingFoundMessage="No account or organization by that name."
        maw={520}
      />
      <Text size="xs" c={saved ? "teal" : "dimmed"} fw={saved ? 500 : 400} data-testid="github-owners-saved" aria-live="polite">
        {action.busy ? "Saving…" : saved ? "Saved" : "Each change saves as you make it."}
      </Text>
      {action.failed && <Failed failure={action.failed} />}
      <ErrorAlert error={error} remedy={RELOAD} />
    </Stack>
  );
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
  // The page's one send, made as it opens: busy from then until the connection is saved.
  useEffect(() => {
    if (!code || !state) return;
    let back = "/settings";
    try {
      back = window.sessionStorage.getItem(RETURN_TO) || back;
      window.sessionStorage.removeItem(RETURN_TO);
    } catch {
      // No session storage: Settings shows the connection.
    }
    void action.act(async (run) => {
      await run(api.githubFinish(code, state));
      navigate(back, { replace: true });
    });
  }, [code, state, navigate, action.act]);
  const why = refused ? `GitHub did not connect: ${refused}.` : !code || !state ? "This link holds no GitHub connection to finish. Press Connect GitHub to start again." : action.failed?.said ?? null;
  const more = !refused && code && state ? action.failed?.more : "";
  return (
    <>
      <PageHeader title="Connecting GitHub" />
      {why ? (
        <Stack gap="sm" maw={720}>
          <ErrorAlert error={why} remedy={<Stack gap={4}>{more && <Details>{more}</Details>}<Text size="xs">Press Connect GitHub to try again.</Text></Stack>} />
          <ConnectButton label="Connect GitHub" />
          <Anchor component={Link} to="/settings" size="sm">Back to Settings</Anchor>
        </Stack>
      ) : (
        <Group gap="sm" aria-busy={action.busy || undefined}><Loader size="sm" /><Text size="sm">Finishing the connection.</Text></Group>
      )}
    </>
  );
}
