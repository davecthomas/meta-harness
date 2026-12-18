import { Anchor, Box, Center, Group, Loader, Paper, Stack, Text, Title } from "@mantine/core";
import { api } from "../../api";
import { useData } from "../../data";
import { useNow } from "../../clock";
import { when } from "../../components/ui";
import type { RepoActivity } from "./api";
import { ReadFailed } from "../../components/ReadFailed";
import { DayGrid } from "./DayGrid";

// What each pull request state means, and its color: the two that need an operator are the strongest. Blocked
// and waiting count the pull requests whose tasks the Task Manager says the operator has, as Needs you does.
export const PR_STATES = [
  { key: "blocked", label: "Blocked", color: "var(--mantine-color-red-6)" },
  { key: "waiting", label: "Waiting", color: "var(--mantine-color-orange-5)" },
  { key: "in_review", label: "In review", color: "var(--mantine-color-blue-5)" },
  // Open on the code host with its task over: nobody is asked to act on it, so it is not counted as waiting.
  { key: "left_open", label: "Left open", color: "var(--mantine-color-gray-7)" },
  { key: "merged", label: "Merged", color: "var(--mantine-color-teal-3)" },
  { key: "closed", label: "Closed", color: "var(--mantine-color-gray-5)" },
] as const;
// A pull request whose task an outside system holds: it asks nothing of anyone, whatever state it was in.
const HELD = { key: "held", label: "Waiting on a service", color: "var(--mantine-color-gray-4)" } as const;
// One repo's days of activity as a grid shaded by how much Muxxy did, with how many pull requests are in each state.
function RepoPullRequests({ repo, today, window }: { repo: RepoActivity; today: Date; window: number }) {
  const states = repo.states;
  return (
    <Paper p="md" radius="md" withBorder data-testid={`repo-activity-${repo.repo}`}>
      <Group justify="space-between" gap="xs" mb="sm">
        <Title order={3} fz="md" fw={500} ff="monospace" style={{ overflowWrap: "anywhere", minWidth: 0 }}>
          <Anchor href={`https://github.com/${repo.repo}`} target="_blank" rel="noreferrer" inherit>{repo.repo}</Anchor>
        </Title>
        <Text size="xs" c="dimmed">{repo.total} pull request{repo.total === 1 ? "" : "s"} · last contribution {when(repo.contributed_at)}</Text>
      </Group>
      <DayGrid days={repo.days ?? []} window={window} today={today} />
      <Group gap="md" mt="sm">
        {[...PR_STATES, ...(states.held ? [HELD] : [])].map((s) => (
          <Group key={s.key} gap={4}>
            <Box w={10} h={10} style={{ borderRadius: 2, background: s.color }} />
            <Text size="xs">{s.label} {states[s.key]}</Text>
          </Group>
        ))}
      </Group>
    </Paper>
  );
}

// Each repo's days of the last 13 weeks, the repos in the planner's order: the most recent
// contribution first. A failed read keeps what the last one found.
export function Activity() {
  const { data: found, error: failed, more } = useData(api.pullRequests());
  // The grid ends on today in the viewer's zone, which is the zone the read asked the planner for.
  const now = useNow(true, 60_000);
  if (!found && !failed) return <Center h={200}><Loader aria-label="Loading the pull requests" /></Center>;
  const today = new Date(now);
  return (
    <>
      <Title order={2} fz="lg" mb="sm">GitHub activity from Muxxy</Title>
      {failed && <ReadFailed what="the pull requests" error={failed} more={more} />}
      {found?.repos.length === 0 && (
        <Paper withBorder p="lg" radius="md" data-testid="no-repo-activity">
          <Text fw={600}>No pull requests in the last {found.days} days</Text>
          <Text size="sm" c="dimmed">A repository in Settings shows here once Muxxy opens a pull request in it.</Text>
        </Paper>
      )}
      <Stack gap="md">
        {found?.repos.map((repo) => <RepoPullRequests key={repo.repo} repo={repo} today={today} window={found.days} />)}
      </Stack>
    </>
  );
}
