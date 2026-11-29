import { useEffect, useState } from "react";
import { Badge, Button, Group, Paper, PasswordInput, TextInput, Title } from "@mantine/core";
import { call } from "../../client";
import { ErrorAlert } from "../../components/ui";

// A user's own sign-in to Jira, as the planner reports it: the account and the token's last four characters.
// Never the token.
export interface MyTrackers {
  // False when the deployment has not turned users' own sign-ins on: Jira is read with the deployment's account.
  enabled: boolean;
  jira: { set: boolean; account: string; hint: string; set_at: string | null };
}

export const trackersApi = {
  mine: () => call<MyTrackers>("/v1/me/trackers"),
  setJira: (account: string, token: string) => call<MyTrackers>("/v1/me/trackers/jira", { method: "PUT", body: JSON.stringify({ account, token }) }),
  removeJira: () => call<MyTrackers>("/v1/me/trackers/jira", { method: "DELETE" }),
};

const say = (err: unknown): string => (err instanceof Error ? err.message : String(err));

// The signed-in user's own Jira account, on their Settings page. Their goals read and write Jira as them. A
// saved token is never shown again: the row names the account and the token's last four characters.
export function JiraAccountSection() {
  const [found, setFound] = useState<MyTrackers | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [account, setAccount] = useState("");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    trackersApi.mine().then(setFound, (err) => setError(`${say(err)}. Reload the page to try again.`));
  }, []);
  if (!found?.enabled) return error ? <ErrorAlert error={error} /> : null;
  const jira = found.jira;

  const act = async (action: () => Promise<MyTrackers>, again: string) => {
    setBusy(true);
    setError(null);
    try {
      setFound(await action());
      setAccount("");
      setToken("");
    } catch (err) {
      setError(`${say(err)}. Press ${again} to try again.`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Paper p="md" withBorder maw={720} mb="lg" data-testid="jira-account">
      <Group gap={8} mb="sm">
        <Title order={4}>Jira</Title>
        {jira.set ? (
          <Badge size="sm" color="teal" variant="light" tt="none">{`Connected as ${jira.account}, token ends in ${jira.hint}`}</Badge>
        ) : (
          <Badge size="sm" color="gray" variant="light" tt="none">Not connected</Badge>
        )}
      </Group>
      <ErrorAlert error={error} />
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void act(() => trackersApi.setJira(account.trim(), token), "Save");
        }}
      >
        <Group gap="sm" align="flex-end" wrap="wrap">
          <TextInput id="jira-account-input" label="Jira account" placeholder="name@example.com" value={account} onChange={(e) => setAccount(e.currentTarget.value)} style={{ flex: "1 1 220px" }} />
          <PasswordInput id="jira-token-input" label="API token" aria-label="Jira API token" placeholder={jira.set ? "Paste a new token to replace it" : "Paste your token"} autoComplete="off" value={token} onChange={(e) => setToken(e.currentTarget.value)} style={{ flex: "1 1 220px" }} />
          <Button type="submit" loading={busy} disabled={!account.trim() || !token.trim()}>Save</Button>
          {jira.set && <Button variant="default" disabled={busy} onClick={() => void act(trackersApi.removeJira, "Remove")}>Remove</Button>}
        </Group>
      </form>
    </Paper>
  );
}
